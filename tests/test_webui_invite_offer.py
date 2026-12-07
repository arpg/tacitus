"""The web app in a browser: a sent reply that agrees a meeting time keeps
its card with one button, Send an invite (preprocessor/invite_offer.py;
docs/webchat.md, Action requests).

The owner taps Send on a reply's card in Action requests; once it went,
the bot draws the same card again with the send's line, the invite's line
and one button. The request waits in Action requests again under "Send an
invite", opens to the card with its one button, and at the folded phone's
widths (382, 594, 669, 951) no row holds more than three buttons, the
button is a thumb's size and nothing scrolls sideways. A tap sends the
card's own value, which names the draft alone.

The card is the one invite_offer builds, stored as the web front end
stores a card. Made-up data only."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(1, str(TESTS.parent / "preprocessor"))
from webui_browser import _request, app, browser, settled, stub_factory, wait_for  # noqa: E402,F401  (the fixtures)

WIDTHS = (382, 594, 669, 951)
REQS = "#thread-list .reqs:not(.done) > .req"
MOST_IN_A_ROW = """(card) => Math.max(0, ...[...card.querySelectorAll('.card-actions')].map((row) => {
  const tops = {};
  for (const b of row.querySelectorAll(':scope > .btn')) {
    if (!b.offsetParent) continue;
    const t = Math.round(b.getBoundingClientRect().top);
    tops[t] = (tops[t] || 0) + 1;
  }
  return Math.max(0, ...Object.values(tops));
}))"""
SUBJECT = "Re: Coffee chat"
SAM = "sam.okafor@example.org"


def _offer_card() -> dict:
    """The offer as invite_offer.card draws it, as the web store keeps it."""
    os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-webui-invite-"))
    import invite_offer as io
    rec = {"said": ":white_check_mark: Sent.\n:white_check_mark: Off your list: Coffee chat",
           "when": "Tue Dec 8, 2:00-2:30 PM MT", "route": {"ea_channel": "", "thread_ts": ""},
           "event": {"subject": "Coffee chat", "start": "2026-12-08T14:00:00-07:00",
                     "end": "2026-12-08T14:30:00-07:00", "attendees": SAM}}
    return json.loads(json.dumps(asdict(io.card("draft-1", rec))))


def _sent_and_offered(app, width):
    """A reply's Send card in Action requests, pressed; then the bot's offer
    drawn on it."""
    from playwright.sync_api import expect
    phone = width < 600
    page, stub, errors = app(viewport={"width": width, "height": 844},
                             context={"has_touch": phone, "is_mobile": phone})
    page.wait_for_selector("html[data-placed]", state="attached")
    send = _request(stub, "Confirm send", fields=[{"label": "To", "value": SAM},
                                                  {"label": "Subject", "value": SUBJECT}],
                    actions=[{"id": "approve_send", "label": ":outbox_tray: Send", "value": {"d": 1},
                              "style": "primary", "word": "send"},
                             {"id": "cancel_send", "label": "Cancel", "value": {"d": 1}, "style": "danger",
                              "word": "cancel"},
                             {"id": "edit_draft", "label": ":pencil2: Edit", "value": {"d": 1}, "style": "",
                              "word": "edit"}])
    page.evaluate("location.hash = '#/stream%3A7'")
    block = page.locator(REQS).filter(has=page.locator(".req-what", has_text=SUBJECT))
    block.locator(".req-head").click()
    page.locator(".req.open .card button:has-text('Send')").click()
    wait_for(lambda: [c["action_id"] for c in stub.clicks], equals=["approve_send"])
    wait_for(lambda: stub.find(send["channel"], send["id"])["kind"], equals="status")
    m = stub.find(send["channel"], send["id"])
    stub.change(m, "card", kind="card", card=_offer_card(), text="Sent.")
    expect(page.locator(REQS).filter(has=page.locator(".req-act", has_text="Send an invite"))).to_have_count(1)
    settled(page)
    return page, stub, errors, send


@pytest.mark.parametrize("width", WIDTHS)
def test_the_sent_card_waits_again_with_one_button_at_every_width(app, width):
    from playwright.sync_api import expect
    page, stub, errors, _send = _sent_and_offered(app, width)
    block = page.locator(REQS).filter(has=page.locator(".req-act", has_text="Send an invite"))
    expect(block.locator(".req-what")).to_have_text("Coffee chat")
    expect(block.locator(".req-who")).to_have_text(f"To {SAM} · Tue Dec 8, 2:00-2:30 PM MT")
    # still open where he pressed Send: the button is in front of him
    expect(block.locator(".req-head")).to_have_attribute("aria-expanded", "true")
    card = page.locator(".req.open .req-body .card")
    expect(card.locator(".card-title")).to_contain_text("Sent.")
    expect(card).to_contain_text("Next step: the calendar invite for Tue Dec 8, 2:00-2:30 PM MT.")
    buttons = card.locator(".card-actions button")
    expect(buttons).to_have_count(1)
    expect(buttons.first).to_have_text(re.compile("Send an invite$"))
    expect(buttons.first).to_have_class("btn primary")
    wait_for(lambda: 0 < card.evaluate(MOST_IN_A_ROW) <= 3)
    wait_for(lambda: (box := buttons.first.bounding_box())["height"] >= 36 and box["width"] >= 44)
    wait_for(lambda: page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
    wait_for(lambda: page.evaluate("$('thread-list').scrollWidth - $('thread-list').clientWidth"), equals=0)
    assert not errors, errors


def test_a_tap_sends_the_cards_own_value_once(app):
    from playwright.sync_api import expect
    page, stub, errors, send = _sent_and_offered(app, 382)
    block = page.locator(REQS).filter(has=page.locator(".req-act", has_text="Send an invite"))
    expect(block.locator(".req-head")).to_have_attribute("aria-expanded", "true")
    page.locator(".req.open .card button:has-text('Send an invite')").click()
    wait_for(lambda: [c["action_id"] for c in stub.clicks], equals=["approve_send", "send_invite"])
    assert stub.clicks[-1] == {"channel": send["channel"], "id": send["id"], "action_id": "send_invite",
                               "value": {"draft_id": "draft-1"}}
    expect(page.locator(REQS).filter(has=page.locator(".req-act", has_text="Send an invite"))).to_have_count(0)
    wait_for(lambda: len(stub.clicks), equals=2)
    assert not errors, errors
