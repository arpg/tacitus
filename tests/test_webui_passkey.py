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


_AUTH = {}


def _device(page, verified=True):
    """A phone's authenticator, made up, that answers at once."""
    cdp = page.context.new_cdp_session(page)
    cdp.send("WebAuthn.enable")
    _AUTH[id(cdp)] = cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
        "protocol": "ctap2", "transport": "internal", "hasResidentKey": True,
        "hasUserVerification": True, "isUserVerified": verified,
        "automaticPresenceSimulation": True}})["authenticatorId"]
    return cdp


def _auth_id(cdp) -> str:
    return _AUTH[id(cdp)]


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


HELD = "idb('readonly', (st) => st.get('send-pass')).then((r) => Boolean(r))"   # the device holds a day pass


def _made(page, stub):
    """A passkey made in Settings on this page: the key as root would install it."""
    page.click("#open-settings")
    page.locator("#passkey-row").click()
    wait_for(lambda: stub.passkey_posts)
    page.keyboard.press("Escape")
    made = stub.passkey_posts[0]
    return {"id": made["id"], "public_key": made["public_key"], "rp_id": "localhost",
            "origin": page.url.split("/chat")[0], "name": "test"}


def _waiting(page, card_id):
    """The waiting block of the card `card_id` (the stub's message id). By
    its id, never by its place: an answered card leaves the waiting list
    when the app reads the list again, 300 ms after its status line comes
    (tapSoon), so from then on the n-th block is another card, or none."""
    return page.locator(f"#thread-list .reqs:not(.done) > .req[data-id='{card_id}']")


def _send(page, card_id):
    """Open the waiting Send card `card_id` and tap Send: its block."""
    block = _waiting(page, card_id)
    block.locator(".req-head").click()
    block.locator(".card button:has-text('Send')").click()
    return block


def _answered(page, card_id):
    """Once the answered card `card_id` has left the waiting list: the bot's
    status line came and the app drew the list again. The next Send waits
    for this, as a person sees the list settle. A list drawn while a Send is
    on its way replaces that card when another open card sits above it (a
    disabled button loses the focus, so renderThreads keeps the first open
    card): the card shows Send again and loses its note. Until the app keeps
    the card in flight, no such drawing may land during the next Send."""
    from playwright.sync_api import expect
    expect(_waiting(page, card_id)).to_have_count(0)


def test_one_signed_send_gives_the_device_a_day_pass_and_the_next_send_asks_nothing(app):
    """The first Send is signed by the device and its answer carries the
    day pass, which the app keeps on the device. The second Send carries
    the pass and no signature: the authenticator is taken away, so a prompt
    would fail. A pass the bot says has ended is dropped, and the device
    signs again."""
    from playwright.sync_api import expect
    page, stub, errors = _open(app)
    cdp = _device(page)
    key = _made(page, stub)
    stub.day_pass = "the-pass-of-the-day-0123456789abcdefghijk"
    stub.proof_ask = {"challenge": pk.b64u(b"1" * 32), "timeout_s": 300, "pass_ok": True,
                      "keys": [{"id": key["id"], "rp_id": "localhost", "origin": key["origin"]}]}
    third, second, first = [_request(stub, actions=[{"id": "approve_send", "label": ":outbox_tray: Send", "value": {"d": 1},
                                                     "style": "primary", "word": "send"}])["id"] for _ in range(3)]
    page.evaluate("location.hash = '#/stream%3A7'")
    expect(page.locator("#thread-list .reqs:not(.done) > .req")).to_have_count(3)   # newest first: tapped top down

    _send(page, first)                                             # the first: the device signs
    wait_for(lambda: len(stub.clicks), equals=1)
    assert stub.clicks[0]["id"] == first
    assert pk.verify(stub.clicks[0]["proof"]["assertion"], stub.proof_ask["challenge"], [key])
    wait_for(lambda: page.evaluate(HELD), equals=True)
    # sealed in IndexedDB with a key the page cannot export; Web Storage holds none of it
    wait_for(lambda: page.evaluate("JSON.stringify(Object.entries(localStorage)).includes('the-pass-of-the-day')"), equals=False)
    wait_for(lambda: page.evaluate("idb('readonly', (st) => st.get('send-pass')).then((r) => r.key.extractable)"), equals=False)
    _answered(page, first)

    # No authenticator now: a Send that asked the device would fail.
    for a in cdp.send("WebAuthn.getCredentials", {"authenticatorId": _auth_id(cdp)})["credentials"]:
        cdp.send("WebAuthn.removeCredential", {"authenticatorId": _auth_id(cdp), "credentialId": a["credentialId"]})
    _send(page, second)                                            # the second: the pass, no prompt
    wait_for(lambda: len(stub.clicks), equals=2)
    assert stub.clicks[1]["id"] == second
    assert stub.clicks[1]["proof"] == {"challenge": stub.proof_ask["challenge"], "pass": stub.day_pass}
    _answered(page, second)

    # The bot ends the pass (the gate restarted): the app drops it and asks the device, which has no key now.
    stub.day_pass = "another-pass-0123456789abcdefghijklmnopqrs"
    block = _send(page, third)
    wait_for(lambda: stub.passes_refused, equals=["the-pass-of-the-day-0123456789abcdefghijk"])
    wait_for(lambda: page.evaluate(HELD), equals=False)
    expect(block.locator(".card-note")).to_have_text("Nothing was sent. Tap again to confirm on this device.")
    wait_for(lambda: len(stub.clicks), equals=2)                   # the Send is over: nothing went on the ended pass
    assert [e for e in errors if "428" not in e] == []
