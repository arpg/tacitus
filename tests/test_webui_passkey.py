"""The passkey for Send in the web app (docs/webchat.md, A passkey for
Send), in a real browser with a virtual authenticator: Settings makes a
passkey and posts its public half; a Send the bot answers with a request to
sign goes again with the device's signature, and that signature passes the
gate's own check (graph_gate_passkey.verify). Made-up data only."""
import re
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))
from webui_browser import (  # noqa: E402,F401  (the fixtures and helpers)
    _request, app, browser, stub_factory, wait_for)

import graph_gate_passkey as pk  # noqa: E402


def _device(page, verified=True):
    """A phone's authenticator, made up, that answers at once."""
    cdp = page.context.new_cdp_session(page)
    cdp.send("WebAuthn.enable")
    cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
        "protocol": "ctap2", "transport": "internal", "hasResidentKey": True,
        "hasUserVerification": True, "isUserVerified": verified, "automaticPresenceSimulation": True}})
    return cdp


def _open(app):
    """The app on http://localhost (a passkey needs a name, not a number)."""
    page, stub, errors = app(settings=["routing", "notify", "passkey"])
    page.goto(page.url.replace("127.0.0.1", "localhost"))
    page.wait_for_selector(".thread-item")
    return page, stub, errors


def _send_card(page, stub):
    """A Send card in Action requests, opened in place: its locator."""
    _request(stub, fields=[{"label": "To", "value": "pat@example.org"}, {"label": "Subject", "value": "Re: Room for Friday"}],
             actions=[{"id": "approve_send", "label": ":outbox_tray: Send", "value": {"d": 1}, "style": "primary", "word": "send"},
                      {"id": "cancel_send", "label": "Cancel", "value": {"d": 1}, "style": "danger", "word": "cancel"}])
    page.evaluate("location.hash = '#/stream%3A7'")
    block = page.locator("#thread-list .reqs:not(.done) > .req").first
    block.locator(".req-head").click()
    return block.locator(".card")


def test_settings_makes_a_passkey_and_a_send_is_signed_with_it(app):
    from playwright.sync_api import expect
    page, stub, errors = _open(app)
    _device(page)
    origin = page.url.split("/chat")[0]

    # Settings: the row says it is off; a tap makes the passkey and shows the code and the command.
    page.click("#open-settings")
    row = page.locator("#passkey-row")
    expect(row).to_be_visible()
    expect(page.locator("#passkey-detail")).to_contain_text("Off. Tap to make one")
    row.click()
    wait_for(lambda: stub.passkey_posts)
    made = stub.passkey_posts[0]
    assert made["alg"] == -7 and made["rp_id"] == "localhost"
    expect(page.locator("#passkey-detail")).to_contain_text("code 1A2B-3C4D")
    expect(page.locator("#passkey-detail")).to_contain_text("sudo bash deploy/enable-graph-gate.sh --passkey")
    page.keyboard.press("Escape")

    # The key as root would install it; the gate's request to sign.
    key = {"id": made["id"], "public_key": made["public_key"], "rp_id": "localhost", "origin": origin, "name": "test"}
    challenge = pk.b64u(b"a-made-up-challenge-of-32-bytes!!")
    stub.proof_ask = {"challenge": challenge, "timeout_s": 300,
                      "keys": [{"id": key["id"], "rp_id": "localhost", "origin": origin}]}
    card = _send_card(page, stub)
    card.locator("button:has-text('Send')").click()
    wait_for(lambda: stub.clicks)
    click = stub.clicks[0]
    assert click["action_id"] == "approve_send" and click["proof"]["challenge"] == challenge
    # The browser's signature is one the gate accepts for this challenge and this key...
    assert pk.verify(click["proof"]["assertion"], challenge, [key])["name"] == "test"
    # ...and for no other challenge.
    with pytest.raises(pk.ProofError):
        pk.verify(click["proof"]["assertion"], pk.b64u(b"x" * 32), [key])
    # The browser logs the 428 itself as a failed load; that answer is the
    # request to sign, not an error of the app's.
    assert [e for e in errors if "428" not in e] == []


def test_a_passkey_of_another_address_says_so_and_sends_nothing(app):
    from playwright.sync_api import expect
    page, stub, _errors = _open(app)
    _device(page)
    stub.proof_ask = {"challenge": pk.b64u(b"c" * 32), "timeout_s": 300,
                      "keys": [{"id": pk.b64u(b"k" * 16), "rp_id": "chat.example.org", "origin": "https://chat.example.org"}]}
    card = _send_card(page, stub)
    card.locator("button:has-text('Send')").click()
    expect(card.locator(".card-note")).to_contain_text("made on another address")
    assert stub.clicks == []


def test_no_passkey_row_without_the_gate(app):
    from playwright.sync_api import expect
    page, stub, _errors = app(settings=["routing", "notify", "passkey"], setup=lambda s: s.passkey.update(gate=False))
    page.wait_for_selector(".thread-item")
    page.click("#open-settings")
    expect(page.locator("#go-routing")).to_be_visible()
    expect(page.locator("#passkey-row")).to_be_hidden()
