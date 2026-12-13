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

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent / "preprocessor"))
from webui_browser import (  # noqa: E402,F401  (the fixtures)
    PHONE, SIDEWAYS, SMALL_TARGETS, app, browser, open_item, settled, stub_factory, wait_for,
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


def test_home_shows_the_card_in_its_item_with_a_link_to_its_conversation(app):
    from playwright.sync_api import expect
    held: dict = {}

    def src(tz=""):
        got = F.sources("normal", dm=W.DM, main=W.MAIN)
        got.one_list = True
        if "card" in held:
            c, ask = held["card"], held["ask"]
            item = F.request(c["id"], "send", "Send email", "Re: Tuesday", "To Pat", dm=W.MAIN)
            # the item's copy is as old as the card: the fixture's own stamp is
            # 8:30 today, later than a card posted in a run before that hour,
            # and the app keeps the newer copy
            item.update(thread_key=ask["thread_key"], elsewhere=True, posted_at=c["posted_at"],
                        updated_at=c["updated_at"],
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
    expect(block.locator(".h-reason")).to_have_text("A card waits for your tap")
    pane = open_item(page, f"request:{held['card']['id']}")
    expect(pane.locator("[data-part='req'] .card .card-actions button")).to_have_text(["Send", "Cancel"])  # the card, in its item
    expect(pane.locator("[data-part='choices'] .btn")).to_have_count(0)
    link = pane.locator("[data-part='req'] a.req-from")  # and where it lives
    expect(link).to_have_text("Open the conversation")
    expect(link).to_have_attribute(
        "href", f"#/{quote(W.MAIN, safe='')}/{held['ask']['thread_key']}/{held['card']['id']}")
    link.click()
    expect(page.locator(f"{THREAD_MSGS}.hit[data-id='{held['card']['id']}']")).to_be_visible()
    assert not errors, errors


def test_settings_offers_the_conversation_and_keeps_a_stored_choice(app):
    """An install that stored On Home keeps it, with its cards in their
    Home items; In the conversation is the other choice, and the bot reads
    it at once."""
    from playwright.sync_api import expect
    page, stub, errors = app(home_src=_home, one_list=True, context=CLOCK)
    page.click("#open-settings")
    page.click("#go-home")
    expect(page.locator("input[name='answers'][value='home']")).to_be_checked()
    expect(page.locator("#home-rows input[name='answers']")).to_have_count(2)  # Action requests is no place
    page.click("#home-rows label:has-text('In the conversation')")
    wait_for(lambda: stub.home_posts and stub.home_posts[-1], equals={"answers": "thread"})
    expect(page.locator("#home-note")).to_have_text("Saved.")
    expect(page.locator("input[name='answers'][value='thread']")).to_be_checked()
    wait_for(lambda: (stub.one_list, stub.cards_in_thread), equals=(True, True))
    assert not errors, errors


@pytest.mark.parametrize("width", [382, 594, 669, 951, 1280])
def test_a_new_install_starts_in_the_conversation_and_one_choice_is_always_picked(app, width):
    """A new install starts In the conversation, and the page always has
    one of its two choices picked, at every width (the bot reads the old In
    Action requests as On Home). An older copy of the app that still sends
    In Action requests saves On Home: its cards stay gathered."""
    from playwright.sync_api import expect
    page, stub, errors = app(home_src=_home, one_list=True, cards_in_thread=True, context=CLOCK,
                             viewport={"width": width, "height": 800})
    page.click("#open-settings")
    page.click("#go-home")
    expect(page.locator("input[name='answers'][value='thread']")).to_be_checked()
    expect(page.locator("input[name='answers']:checked")).to_have_count(1)
    page.evaluate("call('POST', '/settings/home', { answers: 'requests' }).then(renderHomeSettings)")
    wait_for(lambda: stub.home_posts[-1:], equals=[{"answers": "requests"}])
    expect(page.locator("input[name='answers'][value='home']")).to_be_checked()
    expect(page.locator("input[name='answers']:checked")).to_have_count(1)
    wait_for(lambda: stub.home_settings["answers"], equals="home")
    assert not errors, errors
