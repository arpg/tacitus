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
    page.wait_for_selector("html[data-placed]", state="attached")
    return page, stub, errors


def _send_card(page, stub):
    """A Send card in its topic of the DM, opened beside Home: its locator."""
    return _send_card_req(page, stub)[0]


def _send_card_req(page, stub):
    """A Send card in its topic of the DM, opened beside Home: (its locator, its request)."""
    req = _request(stub, fields=[{"label": "To", "value": "pat@example.org"}, {"label": "Subject", "value": "Re: Room for Friday"}],
             actions=[{"id": "approve_send", "label": ":outbox_tray: Send", "value": {"d": 1}, "style": "primary", "word": "send"},
                      {"id": "cancel_send", "label": "Cancel", "value": {"d": 1}, "style": "danger", "word": "cancel"}])
    page.evaluate(f"goTo('#/stream%3A7/{req['thread_key']}')")
    return page.locator(f"#messages .msg[data-id='{req['id']}'] .card"), req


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


def test_settings_says_when_the_passkey_file_cannot_be_used(app):
    """The row does not read as off, and a tap makes no passkey that the
    computer would not take."""
    from playwright.sync_api import expect
    page, stub, _errors = _open(app)
    _device(page)
    page.click("#open-settings")
    detail = page.locator("#passkey-detail")
    expect(detail).to_contain_text("Off. Tap to make one")
    stub.passkey = {**stub.passkey, "unusable": True, "status_command": "sudo bash gate.sh --status"}
    page.locator("#passkey-row").click()
    expect(detail).to_contain_text("Not working: the passkey file on your computer cannot be used")
    expect(detail).to_contain_text("sudo bash gate.sh --status")
    assert stub.passkey_posts == []


ELSEWHERE = {"id": pk.b64u(b"k" * 16), "rp_id": "chat.example.org", "origin": "https://chat.example.org"}


def test_a_passkey_of_another_address_says_where_and_sends_nothing(app):
    """A Send on an address the passkey was not made for. The gate's answer
    to the tap puts one line on that card: where the passkey works and where
    this window is. The draft is kept, the same card opens there, and no
    proof (and no press) leaves this page. Send stays: a second tap asks the
    gate again."""
    from playwright.sync_api import expect
    page, stub, _errors = _open(app)
    _device(page)
    stub.proof_ask = {"challenge": pk.b64u(b"c" * 32), "timeout_s": 300, "keys": [ELSEWHERE]}
    card, req = _send_card_req(page, stub)
    send = card.locator("button[data-action='approve_send']")
    here = page.evaluate("location.host")
    away = card.locator(".card-away")
    page.evaluate("""() => { window.most = 0; new MutationObserver(() => { window.most = Math.max(window.most,
      ...[...document.querySelectorAll('.card')].map((c) => c.querySelectorAll('.card-away').length)); })
      .observe(document.body, { childList: true, subtree: true }); }""")
    for _ in range(2):
        send.click()
        expect(away).to_contain_text(f"Your passkey works at chat.example.org. This window is at {here}.")
        expect(away).to_contain_text("Your draft is safe; nothing was sent.")
        there = away.locator("a:has-text('Open this there')")
        expect(there).to_have_attribute("href", f"https://chat.example.org/#/stream%3A7/{req['thread_key']}/{req['id']}")
        expect(send).to_be_enabled()
        expect(away).to_have_count(1)
    wait_for(lambda: page.evaluate("window.most"), equals=1)      # one line at every moment, not two until a redraw
    assert stub.clicks == []
    # Use a passkey on this address too: Settings, at its passkey row.
    away.locator("button:has-text('Use a passkey on this address too')").click()
    expect(page.locator("#passkey-row")).to_be_focused()
    expect(page.locator("#passkey-detail")).to_contain_text("one command on the computer")


REMEMBERED = [{"origin": "https://chat.example.org"}]
APPS = ["https://chat.example.org:8444/other/", "https://chat.example.org/chat/"]
HINT = "Your passkey was made at chat.example.org. Send may ask you to go there."
PHONE = {"width": 390, "height": 844}


def _remembers_another(app):
    """The app on a phone at localhost, whose /api/me names another address."""
    page, stub, errors = app(viewport=PHONE, settings=["routing", "notify", "passkey"],
                             setup=lambda s: (setattr(s, "passkey_addresses", REMEMBERED), setattr(s, "app_addresses", APPS)))
    page.goto(page.url.replace("127.0.0.1", "localhost"))
    page.wait_for_selector("html[data-placed]", state="attached")
    return page, stub, errors


def _beside(stub, req, action):
    """Another card in the topic of the card `req`, with one button."""
    return stub.add(req["channel"], kind="card", thread_key=req["thread_key"], event="card", card={
        **req["card"], "actions": [{"id": action, "label": "Send", "value": {"d": 2}, "style": "primary"}]})


def test_a_remembered_address_adds_a_hint_and_the_gates_answer_opens_the_card_there(app):
    """/api/me names another address: Send is on the card and a hint is
    beside it, with no link. The gate's answer to the tap names that address
    too: the line takes the hint's place, and its link is the same card at
    the app's address there."""
    from playwright.sync_api import expect
    page, stub, _errors = _remembers_another(app)
    stub.proof_ask = {"challenge": pk.b64u(b"d" * 32), "timeout_s": 300, "keys": [ELSEWHERE]}
    card = _send_card(page, stub)
    away = card.locator(".card-away")
    expect(away).to_have_text(HINT)
    expect(away.locator("a, button")).to_have_count(0)
    card.locator("button[data-action='approve_send']").click()
    expect(away).to_contain_text("Your passkey works at chat.example.org.")
    expect(away.locator("a:has-text('Open this there')")).to_have_attribute(
        "href", re.compile(r"^https://chat\.example\.org/chat/#/stream%3A7/[^/]+/[^/]+$"))
    assert stub.clicks == []


def test_a_wrong_remembered_address_never_takes_send_away(app):
    """/api/me names an address that is not this one, and the passkey is of
    this one: Send is on the card, the tap signs and sends here, and the
    hint leaves every card at once, with no reload."""
    from playwright.sync_api import expect
    page, stub, _errors = _remembers_another(app)
    _device(page)
    key = _made(page, stub)
    stub.proof_ask = {"challenge": pk.b64u(b"e" * 32), "timeout_s": 300,
                      "keys": [{"id": key["id"], "rp_id": "localhost", "origin": key["origin"]}]}
    card, req = _send_card_req(page, stub)
    later = _beside(stub, req, "approve_schedule_send")
    other = page.locator(f"#messages .msg[data-id='{later['id']}'] .card")
    expect(card.locator(".card-away")).to_have_text(HINT)
    expect(other.locator(".card-away")).to_have_text(HINT)
    page.evaluate("window.sameLoad = true")
    card.locator("button[data-action='approve_send']").click()
    wait_for(lambda: len(stub.clicks), equals=1)
    click = stub.clicks[0]
    assert click["id"] == req["id"]
    assert pk.verify(click["proof"]["assertion"], stub.proof_ask["challenge"], [key])["name"] == "test"
    expect(page.locator(".card-away")).to_have_count(0)
    expect(other.locator("button[data-action='approve_schedule_send']")).to_be_enabled()
    third = _beside(stub, req, "approve_send")
    expect(page.locator(f"#messages .msg[data-id='{third['id']}'] button[data-action='approve_send']")).to_be_enabled()
    expect(page.locator(".card-away")).to_have_count(0)
    wait_for(lambda: page.evaluate("window.sameLoad"), equals=True)


def test_with_nothing_remembered_the_link_is_the_apps_own_address_there(app):
    """The bot remembers no address and the gate names one where the app
    runs under a path: the link is the same card under that path."""
    from playwright.sync_api import expect
    page, stub, _errors = app(viewport=PHONE, settings=["passkey"], setup=lambda s: setattr(s, "app_addresses", APPS))
    page.goto(page.url.replace("127.0.0.1", "localhost"))
    page.wait_for_selector("html[data-placed]", state="attached")
    stub.proof_ask = {"challenge": pk.b64u(b"f" * 32), "timeout_s": 300, "keys": [ELSEWHERE]}
    card, req = _send_card_req(page, stub)
    expect(card.locator("button[data-action='approve_send']")).to_be_enabled()
    expect(card.locator(".card-away")).to_have_count(0)
    card.locator("button[data-action='approve_send']").click()
    expect(card.locator(".card-away a:has-text('Open this there')")).to_have_attribute(
        "href", f"https://chat.example.org/chat/#/stream%3A7/{req['thread_key']}/{req['id']}")
    assert stub.clicks == []


ASKED = """() => { window.asked = []; const get = navigator.credentials.get.bind(navigator.credentials);
  navigator.credentials.get = (o) => { window.asked.push(o.publicKey.allowCredentials.map((c) => b64u(c.id))); return window.refuse
    ? Promise.reject(new DOMException('no', 'NotAllowedError')) : get(o); }; }"""


def test_of_two_passkeys_only_the_one_of_this_address_signs(app):
    """The gate names a passkey of another address first and one of this
    address: the device is asked for this address's alone, and it sends."""
    page, stub, _errors = _open(app)
    _device(page)
    key = _made(page, stub)
    stub.proof_ask = {"challenge": pk.b64u(b"g" * 32), "timeout_s": 300,
                      "keys": [ELSEWHERE, {"id": key["id"], "rp_id": "localhost", "origin": key["origin"]}]}
    page.evaluate(ASKED)
    card = _send_card(page, stub)
    card.locator("button[data-action='approve_send']").click()
    wait_for(lambda: len(stub.clicks), equals=1)
    assert stub.clicks[0]["proof"]["assertion"]["id"] == key["id"]
    wait_for(lambda: page.evaluate("window.asked"), equals=[[key["id"]]])


def test_a_passkey_replaced_between_two_taps_sends_nothing(app):
    """A tap the device did not confirm keeps its request to sign for the
    next tap. The passkey is replaced by one of another address in between:
    the gate refuses the old request, and the tap after it asks anew and
    says where the passkey works, with the device asked nothing."""
    from playwright.sync_api import expect
    page, stub, _errors = _open(app)
    _device(page)
    key = _made(page, stub)
    stub.proof_ask = {"challenge": pk.b64u(b"h" * 32), "timeout_s": 300,
                      "keys": [{"id": key["id"], "rp_id": "localhost", "origin": key["origin"]}]}
    page.evaluate(ASKED)
    page.evaluate("window.refuse = true")
    card = _send_card(page, stub)
    send = card.locator("button[data-action='approve_send']")
    send.click()
    expect(card.locator(".card-note")).to_have_text("Nothing was sent. Tap again to confirm on this device.")
    stub.proof_ask = {"challenge": pk.b64u(b"i" * 32), "timeout_s": 300, "keys": [ELSEWHERE]}
    refused = []
    stub.click = lambda _ch, _mid, body: refused.append(body) or "That request to confirm is over. Tap Send again."
    page.evaluate("window.refuse = false")
    send.click()
    expect(card.locator(".card-note")).to_have_text("That request to confirm is over. Tap Send again.")
    assert [r["proof"]["challenge"] for r in refused] == [pk.b64u(b"h" * 32)]
    send.click()
    expect(card.locator(".card-away")).to_contain_text("Your passkey works at chat.example.org.")
    wait_for(lambda: (len(refused), stub.clicks), equals=(1, []))
    wait_for(lambda: page.evaluate("window.asked.length"), equals=2)      # none for the passkey of the other address


def test_a_copy_of_the_card_that_comes_during_a_tap_does_not_take_its_words(app):
    """The live stream can bring the card again, unchanged, while the device
    asks (a stream that reconnects sends it twice). The card pressed stays, so
    the words for the tap and the request to sign it kept are on screen."""
    from playwright.sync_api import expect
    page, stub, _errors = _open(app)
    _device(page)
    key = _made(page, stub)
    stub.proof_ask = {"challenge": pk.b64u(b"n" * 32), "timeout_s": 300,
                      "keys": [{"id": key["id"], "rp_id": "localhost", "origin": key["origin"]}]}
    page.evaluate("""() => { const get = navigator.credentials.get.bind(navigator.credentials); let first = true;
      navigator.credentials.get = (o) => { if (!first) return get(o); first = false;
        return new Promise((_, no) => { window.dismiss = () => no(new DOMException('no', 'NotAllowedError')); }); }; }""")
    page.evaluate("""() => { const was = ingest; window.copies = 0; ingest = (...a) => { was(...a); window.copies += 1; }; }""")
    card, req = _send_card_req(page, stub)
    send = card.locator("button[data-action='approve_send']")
    send.click()
    expect(card.locator(".card-note")).to_have_text("Confirm on this device...")
    before = page.evaluate("window.copies")
    with stub.cond:
        stub._event("message", next(m for m in stub.messages if m["id"] == req["id"]))
    wait_for(lambda: page.evaluate("window.copies") > before)
    page.evaluate("window.dismiss()")
    expect(card.locator(".card-note")).to_have_text("Nothing was sent. Tap again to confirm on this device.")
    send.click()
    wait_for(lambda: len(stub.clicks), equals=1)


def test_settings_says_where_each_passkey_works(app):
    from playwright.sync_api import expect
    page, stub, _errors = app(settings=["routing", "notify", "passkey"], setup=lambda s: s.passkey.update(
        passkeys=1, origins=["https://chat.example.org"]))
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    here = page.evaluate("location.host")
    expect(page.locator("#passkey-detail")).to_contain_text(f"Made at chat.example.org; this is {here}.")


def test_no_passkey_row_without_the_gate(app):
    from playwright.sync_api import expect
    page, stub, _errors = app(settings=["routing", "notify", "passkey"], setup=lambda s: s.passkey.update(gate=False))
    page.wait_for_selector("html[data-placed]", state="attached")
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


def _send(page, req):
    """Open the Send card `req` in its topic of the DM beside Home and tap
    Send: the card. By its message id, never by its place: every card here
    has the same title, and the topic on show before may still be drawn."""
    page.evaluate(f"goTo('#/stream%3A7/{req['thread_key']}')")
    card = page.locator(f"#messages .msg[data-id='{req['id']}'] .card")
    card.locator("button:has-text('Send')").click()
    return card


def _answered(page, req):
    """Once the bot's status line for the card `req` is drawn in its place:
    the next Send waits for it, as a person sees the card answered."""
    from playwright.sync_api import expect
    expect(page.locator(f"#messages .msg[data-id='{req['id']}']")).to_contain_text("Done: approve_send.")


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
    reqs = [_request(stub, actions=[{"id": "approve_send", "label": ":outbox_tray: Send", "value": {"d": 1},
                                     "style": "primary", "word": "send"}]) for _ in range(3)]
    wait_for(lambda: page.evaluate("(S.channels.find((c) => c.kind === 'dm') || {}).waiting"), equals=3)

    _send(page, reqs[0])                                           # the first: the device signs
    wait_for(lambda: len(stub.clicks), equals=1)
    assert stub.clicks[0]["id"] == reqs[0]["id"]
    assert pk.verify(stub.clicks[0]["proof"]["assertion"], stub.proof_ask["challenge"], [key])
    wait_for(lambda: page.evaluate(HELD), equals=True)
    # sealed in IndexedDB with a key the page cannot export; Web Storage holds none of it
    wait_for(lambda: page.evaluate("JSON.stringify(Object.entries(localStorage)).includes('the-pass-of-the-day')"), equals=False)
    wait_for(lambda: page.evaluate("idb('readonly', (st) => st.get('send-pass')).then((r) => r.key.extractable)"), equals=False)
    _answered(page, reqs[0])

    # No authenticator now: a Send that asked the device would fail.
    for a in cdp.send("WebAuthn.getCredentials", {"authenticatorId": _auth_id(cdp)})["credentials"]:
        cdp.send("WebAuthn.removeCredential", {"authenticatorId": _auth_id(cdp), "credentialId": a["credentialId"]})
    _send(page, reqs[1])                                           # the second: the pass, no prompt
    wait_for(lambda: len(stub.clicks), equals=2)
    assert stub.clicks[1]["id"] == reqs[1]["id"]
    assert stub.clicks[1]["proof"] == {"challenge": stub.proof_ask["challenge"], "pass": stub.day_pass}
    _answered(page, reqs[1])

    # The bot ends the pass (the gate restarted): the app drops it and asks the device, which has no key now.
    stub.day_pass = "another-pass-0123456789abcdefghijklmnopqrs"
    card = _send(page, reqs[2])
    wait_for(lambda: stub.passes_refused, equals=["the-pass-of-the-day-0123456789abcdefghijk"])
    wait_for(lambda: page.evaluate(HELD), equals=False)
    expect(card.locator(".card-note")).to_have_text("Nothing was sent. Tap again to confirm on this device.")
    wait_for(lambda: len(stub.clicks), equals=2)                   # the Send is over: nothing went on the ended pass
    assert [e for e in errors if "428" not in e] == []
