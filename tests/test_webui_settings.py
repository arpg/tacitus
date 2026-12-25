"""The web app in a browser: Add a device and Settings.

Pair a phone offers the relay on this machine's own address, Approve sends
the card-button choice, the Phones list stacks at phone width; the
Settings screen renders the routing table and saves it, the Models page
opens on one pick, the Settings menu fits a phone and shows only what the
bot serves, and Notifications save each change at once.

The browser fixtures (one Chromium per file, a fresh context and stub per
test) and the helpers more than one file uses are in tests/webui_browser.py;
tests/test_webui.py holds the checks that need no browser.
"""
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from webui_browser import (  # noqa: E402,F401  (the fixtures and helpers)
    SIDEWAYS, SUBS, app, browser, frames, open_devices, settled, stub_factory, wait_for,
)
from plain_words import JARGON  # noqa: E402


def test_pair_a_phone_offers_the_relay_on_this_machines_own_address(app):
    """On a loopback origin (no public_url: no tailnet) "Add a device" makes
    no link a phone could not open. It offers "Phone not on your network",
    which asks for a link to the relay's copy of the app with the bot's
    bundle hash and says what the phone may do once approved."""
    from playwright.sync_api import expect
    pytest.importorskip("cryptography")
    page, stub, errors = app(relay_pairing=True, sign=True)
    page.wait_for_selector("html[data-placed]", state="attached")
    open_devices(page)
    expect(page.locator("#phone-note")).to_contain_text('This address does not open on a phone. Use "Phone not on your network" instead.')
    button = page.locator("#phone-relay")
    expect(button).to_be_visible()
    expect(button).to_have_text("Phone not on your network")
    wait_for(lambda: stub.pairs == [] and not page.input_value("#phone-link"))
    button.click()
    link = wait_for(lambda: page.input_value("#phone-link"), 5)
    wait_for(lambda: stub.pairs, equals=[{"via": "relay"}])
    assert link.startswith("https://relay.example.net/#tr2=")
    import base64
    assert json.loads(base64.urlsafe_b64decode(link.split("#tr2=")[1] + "=="))["b"] == stub.bundle.hash
    expect(page.locator("#phone-note")).to_contain_text(
        "once you tap Approve below it can read and reply, and press buttons only if you allow it.")
    expect(page.locator("#phone-note")).to_contain_text("Never send this link through chat or mail.")
    expect(button).to_be_hidden()
    wait_for(lambda: page.evaluate("$('phone-qr').width") > 0)
    assert not errors, errors


def test_a_slow_list_of_devices_never_shows_an_approved_one_as_waiting(app):
    """Away from home every call goes through the relay on its own, so two
    reads of one list can answer out of order: the list read after the
    first Approve answers after the one read after the second. The list
    shows both approved, as the newer read says."""
    from playwright.sync_api import expect
    page, stub, errors = app(relay_pairing=True, context={"service_workers": "block"})  # it routes the page's requests
    stub.devices[:] = [{"id": n * 16, "name": name, "paired_at": 1793400000, "origin": "relay", "pending": True,
                        "code": code, "cards_allowed": False, "bundle_verified": False}
                       for n, name, code in (("1", "phone", "123456"), ("2", "tablet", "654321"))]
    reads, held = [], []  # the second read of the list is held until the test lets it go; the rest go at once

    def route(r):
        reads.append(r.request.url)
        if len(reads) == 2:
            held.append(r)
        else:
            r.continue_()
    page.route("**/api/relay/devices", route)
    pumped = lambda: page.evaluate("true") and held  # noqa: E731 - a route reaches the test only inside a Playwright call
    page.wait_for_selector("html[data-placed]", state="attached")
    open_devices(page)
    phone, tablet = (page.locator(f"#phone-devices li[data-device='{n * 16}']") for n in "12")
    expect(tablet).to_contain_text("waits for approval")
    page.evaluate("clearInterval(addDevice.timer)")  # its 3-second read would draw the list again under the check
    phone.locator("button", has_text="Approve").click()
    wait_for(pumped)
    old = held[0]
    answer = old.fetch()  # the read after the first Approve, answered by the bot now: the tablet waits
    tablet.locator("button", has_text="Approve").click()
    wait_for(lambda: len(stub.approvals) == 2)
    expect(tablet).to_contain_text("not on your network")
    with page.expect_event("requestfinished", lambda r: r.url.endswith("/relay/devices")):
        old.fulfill(response=answer)  # and it comes back last
    frames(page)
    expect(page.locator("#phone-devices")).not_to_contain_text("waits for approval")  # main's app drew it here
    settled(page)
    expect(page.locator("#phone-devices")).not_to_contain_text("waits for approval")
    expect(page.locator("#phone-devices button", has_text="Approve")).to_have_count(0)
    assert not errors, errors


def test_approve_sends_the_card_button_choice(app):
    """Beside a relay-origin phone that waits, "Allow card buttons on this
    phone" is off; Approve sends `cards` false, or true once ticked. An
    own-origin phone has no such box."""
    from playwright.sync_api import expect
    page, stub, errors = app(relay_pairing=True)
    stub.devices[:] = [
        {"id": "1" * 16, "name": "phone", "paired_at": 1793400000, "origin": "relay", "pending": True,
         "code": "123456", "cards_allowed": False, "bundle_verified": False},
        {"id": "2" * 16, "name": "tablet", "paired_at": 1793400000, "origin": "relay", "pending": True,
         "code": "654321", "cards_allowed": False, "bundle_verified": False},
        {"id": "3" * 16, "name": "laptop", "paired_at": 1793400000, "origin": "own", "pending": False}]
    page.wait_for_selector("html[data-placed]", state="attached")
    open_devices(page)
    phone, tablet = (page.locator(f"#phone-devices li[data-device='{n * 16}']") for n in "12")
    expect(phone).to_contain_text("code 123 456, waits for approval")
    expect(phone.locator("input[type=checkbox]")).not_to_be_checked()
    expect(page.locator("#phone-devices li[data-device='3333333333333333'] input")).to_have_count(0)
    phone.locator("button", has_text="Approve").click()
    tablet.locator("input[type=checkbox]").check()
    tablet.locator("button", has_text="Approve").click()
    # Two approvals on their way at once reach the bot in either order.
    wait_for(lambda: sorted(stub.approvals, key=lambda a: a["device"]),
             equals=[{"device": "1" * 16, "cards": False}, {"device": "2" * 16, "cards": True}])
    expect(tablet).to_contain_text("not on your network, app not checked")
    expect(tablet.locator("input[type=checkbox]")).to_be_checked()
    assert not errors, errors


def test_each_phone_is_stacked_at_phone_width(app):
    """At 390px a phone that waits shows its name, then the card-button box,
    then Approve and Remove filling the last line, each 44px high; on a
    wide screen the same parts sit in one row."""
    from playwright.sync_api import expect
    device = {"id": "1" * 16, "name": "phone", "paired_at": 1793400000, "origin": "relay",
              "pending": True, "code": "123456", "cards_allowed": False, "bundle_verified": False}
    boxes = ("[...$('phone-devices').querySelector('li').children].map((c) => {"
             " const r = c.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; })")
    for width, stacked in ((390, True), (1280, False)):
        page, stub, errors = app(relay_pairing=True, viewport={"width": width, "height": 844})
        stub.devices[:] = [dict(device)]
        page.wait_for_selector("html[data-placed]", state="attached")
        open_devices(page)
        expect(page.locator("#phone-devices li[data-device]")).to_contain_text("waits for approval")
        def laid_out(got):
            (nl, nt, nw, _), (bl, bt, bw, _), approve, remove = got
            if stacked:
                return (nt < bt < approve[1] == remove[1] and nl == bl == approve[0]
                        and nw == bw == approve[2] + 8 + remove[2] and approve[2] == remove[2]
                        and approve[3] >= 44 and remove[3] >= 44)
            return nl < bl < approve[0] < remove[0]
        wait_for(lambda: laid_out(page.evaluate(boxes)), msg=width)
        assert not errors, errors


def test_the_settings_screen_renders_the_rows_and_saves_the_table(app):
    """Under Advanced the screen draws a row per task from /settings/routing:
    the value checked, a value a floor refuses disabled with the floor's
    line under the row, the model it runs on now, and the local model's
    state. A task with a Codex route picks its hosted model, Claude or
    Codex; another says what Hosted means there. Save posts the enabled
    choices and redraws from the answer; a refusal stays on screen. The
    pick at the top saves the switch alone, at once, and the rows that
    follow it move with it."""
    from playwright.sync_api import expect
    page, stub, errors = app(settings=True)
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    page.click("#go-routing")
    expect(page.locator("#settings-title")).to_have_text("Models")
    # the one pick heads the page: the hosted model of every task not set apart
    switch = page.locator("#settings-default")
    expect(switch.locator(".s-name")).to_have_text("Which AI does the work")
    expect(switch.locator("label")).to_have_text(["Claude", "Codex"])
    expect(switch.locator("input[value=codex]")).to_be_checked()
    expect(switch.locator("p").first).to_have_text("Tacitus does its work with the AI you pick.")
    # these made-up rows run on the owner's own model and set one task apart: the line says so
    expect(switch.locator(".s-custom")).to_have_text(
        "Custom settings are on. Some tasks run on your own model or have their own pick. "
        "A pick here changes only the tasks that follow it.")
    advanced = page.locator("#settings-advanced")
    expect(page.locator("#settings-rows")).to_be_hidden()
    switch.locator("button", has_text="Open Advanced").click()   # it opens the rest in place
    expect(advanced).to_have_attribute("open", "")
    expect(advanced.locator("summary")).to_be_focused()
    expect(page.locator("#routing-settings .s-key").first).to_have_text(
        "Each task runs on your own model, on one of the AI services, or on Auto, which lets Tacitus choose. "
        "Where a task can use more than one AI service, you can choose which.")
    # the presets head Advanced: a button each, and Save current as...
    presets = page.locator("#settings-presets")
    expect(presets.locator(".s-name")).to_have_text("Presets")
    expect(presets.locator(".ways button")).to_have_text(["Private", "All Claude", "All Codex"])
    expect(presets.locator(".ways button[aria-pressed=true]")).to_have_count(0)
    rows = page.locator("#settings-rows li")
    expect(rows).to_have_count(4)
    expect(page.locator("#settings-local")).to_have_text("Local model local-27b: reachable. Answered 2 min ago.")
    drafting, mail, review, chat = (page.locator(f'#settings-rows li[data-task="{t}"]')
                                    for t in ("drafting", "mail", "review", "chat"))
    expect(drafting.locator(".s-name")).to_contain_text("Writing replies")
    expect(drafting.locator("input[value=auto]")).to_be_checked()
    expect(drafting.locator(".s-now")).to_have_text("Now on your own model. Auto picked your own model.")
    expect(drafting.locator(".s-note")).to_have_text("On Claude or Codex: the model that asks for the reply writes it.")
    # each choice reads your own model, what the hosted choice runs on, or Auto: a reply
    # is written by the model that runs the turn, whichever that is
    expect(drafting.locator(".seg").first.locator("label")).to_have_text(
        ["Your own model", "The model that runs the turn", "Auto"])
    expect(chat.locator(".seg").first.locator("label").nth(1)).to_have_text("Codex")
    expect(drafting.locator(".s-hosted")).to_have_count(0)
    expect(drafting.locator(".s-floor")).to_have_count(0)
    expect(mail.locator("input[value=hosted]")).to_be_disabled()
    expect(mail.locator("input[value=local]")).to_be_enabled()
    expect(mail.locator(".s-floor")).to_have_text("Claude and Codex are off here while you keep some mail "
                                                  "away from hosted models (a domain, an address or "
                                                  "admissions mail), so that mail never reaches them.")
    expect(review.locator("input[value=hosted]")).to_be_checked()
    for v in ("local", "auto"):
        expect(review.locator(f"input[value={v}]")).to_be_disabled()
    expect(review.locator(".s-floor")).to_have_text("Always Claude or Codex: these are judgment calls.")
    expect(review.locator(".s-now")).to_have_text(
        "Now on Claude. These are judgment calls, so your own model never makes them.")
    expect(chat.locator(".s-hosted .s-sub")).to_have_text("Hosted model")
    expect(chat.locator("input[name=hosted-chat][value=codex]")).to_be_checked()
    expect(chat.locator(".s-hosted label")).to_have_text(["Claude", "Codex"])
    expect(chat.locator(".s-now")).to_have_text("Now on Codex. Auto picked Codex.")
    expect(chat.locator(".s-note")).to_contain_text("mail mediation is off")
    # the chat floor: your own model is not offered for talking with you yet, and the row says why
    expect(chat.locator(".seg").first.locator("label")).to_have_text(["Your own model", "Codex", "Auto"])
    expect(chat.locator("input[name=route-chat][value=local]")).to_be_disabled()
    expect(chat.locator(".s-floor")).to_have_text(
        "Your own model does not hold up in conversation yet. Talking with you and finding meeting times "
        "stay on Claude or Codex for now.")
    # a task that can use both says whether it follows the pick at the top or is set apart
    expect(chat.locator(".s-own")).to_have_text("Follows your pick at the top.")
    expect(review.locator(".s-own")).to_have_text("Set for this task. Use default")
    expect(review.locator("input[name=hosted-review][value=claude]")).to_be_checked()
    expect(drafting.locator(".s-own")).to_have_count(0)
    # the "?" beside a name the bot gives help for: it opens and closes the note under the row
    expect(review.locator(".s-help-btn")).to_have_count(0)
    expect(chat.locator(".s-help-btn")).to_have_count(0)
    ask = drafting.locator(".s-help-btn")
    expect(ask).to_have_attribute("aria-label", 'What is "Writing replies"?')
    expect(ask).to_have_attribute("aria-expanded", "false")
    expect(drafting.locator(".s-help")).to_be_hidden()
    ask.click()
    expect(drafting.locator(".s-help")).to_have_text(
        "Writes the text of an email reply in your voice. Nothing goes out until you tap Send.")
    expect(ask).to_have_attribute("aria-expanded", "true")
    expect(mail.locator(".s-help")).to_be_hidden()                 # each row opens its own
    ask.click()
    expect(drafting.locator(".s-help")).to_be_hidden()
    drafting.locator("input[value=hosted]").check()
    chat.locator("input[name=hosted-chat][value=claude]").check()
    page.click("#settings-save")
    expect(page.locator("#settings-note")).to_have_text("Saved. Each task uses its model from its next run.")
    wait_for(lambda: stub.settings_posts, equals=[{"tasks": {"drafting": "hosted", "mail": "auto", "review": "hosted",
                                              "chat": "auto"}, "hosted": {"chat": "claude"}}])
    expect(drafting.locator("input[value=hosted]")).to_be_checked()
    expect(drafting.locator(".s-now")).to_have_text("Now on Claude. Set to Claude.")
    expect(chat.locator("input[name=hosted-chat][value=claude]")).to_be_checked()
    expect(chat.locator(".s-now")).to_have_text("Now on Claude. Auto picked Claude.")
    expect(chat.locator(".s-note")).to_have_count(0)
    expect(chat.locator(".s-own")).to_have_text("Set for this task. Use default")
    # Use default: the task follows the pick at the top again; Save sends 'default' for it
    # and nothing for a row left alone
    chat.locator(".s-own button").click()
    expect(chat.locator("input[name=hosted-chat][value=codex]")).to_be_checked()
    expect(chat.locator(".s-own")).to_have_text("Follows your pick at the top.")
    page.evaluate("document.getElementById('settings-note').textContent = ''")  # wait for this save's own line
    page.click("#settings-save")
    expect(page.locator("#settings-note")).to_have_text("Saved. Each task uses its model from its next run.")
    wait_for(lambda: stub.settings_posts[1], equals={"tasks": {"drafting": "hosted", "mail": "auto", "review": "hosted",
                                                "chat": "auto"}, "hosted": {"chat": "default"}})
    expect(chat.locator(".s-own")).to_have_text("Follows your pick at the top.")
    # the pick at the top saves the switch alone, at once: a row that follows it moves with
    # it, a row set apart stays, and Advanced stays open
    switch.locator("input[value=claude]").check()
    expect(page.locator("#simple-note")).to_have_text("Saved. The change starts with each task's next run.")
    wait_for(lambda: stub.settings_posts[2], equals={"hosted_default": "claude"})
    expect(switch.locator("input[value=claude]")).to_be_checked()
    expect(chat.locator("input[name=hosted-chat][value=claude]")).to_be_checked()
    expect(chat.locator(".s-own")).to_have_text("Follows your pick at the top.")
    expect(review.locator("input[name=hosted-review][value=claude]")).to_be_checked()
    expect(review.locator(".s-own")).to_have_text("Set for this task. Use default")
    expect(advanced).to_have_attribute("open", "")
    # a value the bot refuses: the reason stays on screen and nothing changes
    page.evaluate("document.querySelector('#settings-rows li[data-task=review] input[value=local]').disabled = false")
    review.locator("input[value=local]").check()
    page.click("#settings-save")
    expect(page.locator("#settings-note")).to_have_text(
        'Not saved: "Checking its own work" always stays on Claude or Codex: these are judgment calls, '
        'so your own model never makes them.')
    wait_for(lambda: stub.routing["rows"][2]["value"], equals="hosted")
    # a preset: pressed, then sent alone on Save; the rows redraw from the answer
    presets.locator(".ways button", has_text="All Claude").click()
    expect(page.locator("#settings-note")).to_have_text("Save applies All Claude.")
    page.click("#settings-save")
    expect(page.locator("#settings-note")).to_have_text(
        "Saved. Each task uses its model from its next run. Reading your mail stays on Auto while you keep "
        "some mail away from hosted models.")
    wait_for(lambda: stub.settings_posts[-1], equals={"preset": "claude"})
    expect(presets.locator(".ways button[aria-pressed=true]")).to_have_text("All Claude")
    expect(chat.locator("input[name=hosted-chat][value=claude]")).to_be_checked()
    # Save current as...: a name typed in the browser's own box keeps the table in force
    page.once("dialog", lambda d: d.accept("Travel week"))
    presets.locator("button", has_text="Save current as...").click()
    expect(page.locator("#settings-note")).to_have_text("Saved as Travel week.")
    wait_for(lambda: stub.settings_posts[-1], equals={"preset": {"save": "Travel week"}})
    expect(presets.locator(".ways button")).to_have_text(["Private", "All Claude", "All Codex", "Travel week"])
    page.click("#settings button[type=submit]")
    expect(page.locator("#settings")).not_to_be_visible()
    assert errors == ["Failed to load resource: the server responded with a status of 400 (Bad Request)"]


# The visible controls of the Settings dialog under 44px high, and whether it runs off the screen's side.
SETTINGS_SMALL = """() => [...document.querySelectorAll('#settings .seg label, #settings button, #settings .toggle')]
    .filter((el) => el.getClientRects().length).map((el) => el.getBoundingClientRect().height).filter((h) => h < 44)"""


SHOWN_ITEMS = "#settings-menu .s-item:visible .s-label"


def plain_routing(model: str = "claude") -> dict:
    """The stub's routing table as a plain install has it: every row on
    the hosted model `model` where it can be, nothing on the owner's own
    model and nothing set apart."""
    import webui_stub_server as W
    r = json.loads(json.dumps(W.ROUTING))
    r["hosted_default"] = model
    for row in r["rows"]:
        hosted = model if len(row["hosted_allowed"]) > 1 else row["hosted"]
        row.update(hosted=hosted, effective="hosted", runs_on=W.STUB_NAMES[hosted],
                   hosted_source="default" if len(row["hosted_allowed"]) > 1 else "fixed")
    return r


def open_models(app, routing=None, ready=None, **kw):
    """(page, stub, errors) with Settings open on the Models page, the stub
    serving `routing` (default its own) with `ready` models set up."""
    page, stub, errors = app(settings=True, **kw)
    if routing is not None:
        stub.routing = routing
    stub.ready = dict(ready or {})
    page.wait_for_selector("html[data-placed]", state="attached")
    if page.locator("#menu").is_visible():
        page.click("#menu")
    page.click("#open-settings")
    page.click("#go-routing")
    return page, stub, errors


def test_the_models_page_opens_on_one_pick_for_a_plain_install(app):
    """A plain install's Models page asks one thing, Claude or Codex, with
    no line about custom settings; Advanced is closed, so no task, preset or
    own-model choice shows. A tap saves the switch alone, at once. Advanced
    opens on every option there is, each task following the pick, and it is
    closed again the next time the page opens."""
    from playwright.sync_api import expect
    page, stub, errors = open_models(app, plain_routing(), viewport={"width": 390, "height": 844},
                                     context={"has_touch": True, "is_mobile": True})
    pick = page.locator("#settings-default")
    expect(pick.locator(".s-name")).to_have_text("Which AI does the work")
    expect(pick.locator("label")).to_have_text(["Claude", "Codex"])
    expect(pick.locator("input[value=claude]")).to_be_checked()
    expect(pick.locator(".s-custom")).to_have_count(0)
    expect(pick).to_have_text("Which AI does the workClaudeCodexTacitus does its work with the AI you pick.")
    expect(page.locator("#settings-advanced")).not_to_have_attribute("open", "")
    for hidden in ("#settings-presets", "#settings-local", "#settings-rows", "#settings-save"):
        expect(page.locator(hidden)).to_be_hidden()
    expect(page.locator("#settings-advanced > summary")).to_have_text("Advanced")
    wait_for(lambda: "own model" not in (shown := page.locator("#routing-settings").inner_text()) and not JARGON.search(shown))
    wait_for(lambda: page.evaluate(SETTINGS_SMALL), equals=[])
    pick.locator("label", has_text="Codex").tap()
    expect(page.locator("#simple-note")).to_have_text("Saved. The change starts with each task's next run.")
    wait_for(lambda: stub.settings_posts, equals=[{"hosted_default": "codex"}])
    expect(pick.locator("input[value=codex]")).to_be_checked()
    expect(page.locator("#settings-rows")).to_be_hidden()
    # Advanced: the presets, the local model's state, a row per task with every value, Save
    page.locator("#settings-advanced > summary").tap()
    expect(page.locator("#settings-presets .ways button")).to_have_text(["Private", "All Claude", "All Codex"])
    expect(page.locator("#settings-local")).to_be_visible()
    rows = page.locator("#settings-rows li")
    expect(rows).to_have_count(4)
    for task in ("drafting", "mail", "review", "chat"):
        expect(rows.locator(f"input[name=route-{task}]")).to_have_count(3)
    chat = page.locator('#settings-rows li[data-task="chat"]')
    expect(chat.locator("input[name=hosted-chat][value=codex]")).to_be_checked()
    expect(chat.locator(".s-own")).to_have_text("Follows your pick at the top.")
    expect(page.locator("#settings-save")).to_be_visible()
    page.click("#settings-back")
    page.click("#go-routing")
    expect(page.locator("#settings-advanced")).not_to_have_attribute("open", "")
    expect(page.locator("#simple-note")).to_have_text("")
    assert not errors, errors


def test_a_custom_install_keeps_its_settings_and_says_so(app):
    """An install with tasks on the owner's own model and a task set apart
    says so in one line under the pick, with a button that opens Advanced.
    A pick then sends the switch alone: the tasks on the owner's own model
    and the task set apart stay where they are, and the line stays."""
    from playwright.sync_api import expect
    page, stub, errors = open_models(app)
    pick = page.locator("#settings-default")
    line = pick.locator(".s-custom")
    expect(line).to_contain_text("Custom settings are on. Some tasks run on your own model or have their own pick.")
    expect(page.locator("#settings-rows")).to_be_hidden()
    pick.locator("label", has_text="Claude").click()
    expect(page.locator("#simple-note")).to_have_text("Saved. The change starts with each task's next run.")
    wait_for(lambda: stub.settings_posts, equals=[{"hosted_default": "claude"}])   # no task value, no override
    expect(line).to_be_visible()
    pick.locator("button", has_text="Open Advanced").click()
    for task in ("drafting", "mail"):
        expect(page.locator(f'#settings-rows li[data-task="{task}"] .s-now')).to_have_text(
            "Now on your own model. Auto picked your own model.")
    review = page.locator('#settings-rows li[data-task="review"]')
    expect(review.locator(".s-own")).to_have_text("Set for this task. Use default")
    wait_for(lambda: [r["effective"] for r in stub.routing["rows"]][:2], equals=["local", "local"])
    # a pick the bot refuses: its reason under the pick, and the saved pick checked again
    page.evaluate("document.querySelector('#settings-default input[value=codex]').value = 'gpt'")
    pick.locator("label", has_text="Codex").click()
    expect(page.locator("#simple-note")).to_have_text("Not saved: The hosted model is Claude or Codex.")
    expect(pick.locator("input[value=claude]")).to_be_checked()
    wait_for(lambda: stub.routing["hosted_default"], equals="claude")
    assert errors == ["Failed to load resource: the server responded with a status of 400 (Bad Request)"]


def test_with_one_ai_set_up_the_page_names_it_instead_of_a_choice(app):
    """With only Claude set up the page says Claude does the work and offers
    no dead choice. When the switch names the model that is not set up, the
    line says so and one button moves the work to the one that is."""
    from playwright.sync_api import expect
    page, stub, errors = open_models(app, plain_routing("claude"), ready={"codex": False})
    pick = page.locator("#settings-default")
    expect(pick.locator("p").first).to_have_text("Claude does the work. Codex is not set up on this computer.")
    expect(pick.locator("input")).to_have_count(0)
    expect(pick.locator("button")).to_have_count(0)
    expect(pick).to_have_text("Which AI does the workClaude does the work. Codex is not set up on this computer.")
    page.click("#settings-back")
    stub.routing = plain_routing("codex")
    page.click("#go-routing")
    expect(pick.locator("p").first).to_have_text(
        "Codex is picked, but it is not set up on this computer. Claude does the work until it is.")
    expect(pick.locator("input")).to_have_count(0)
    pick.locator("button", has_text="Use Claude").click()
    expect(page.locator("#simple-note")).to_have_text("Saved. The change starts with each task's next run.")
    wait_for(lambda: stub.settings_posts, equals=[{"hosted_default": "claude"}])
    expect(pick.locator("p").first).to_have_text("Claude does the work. Codex is not set up on this computer.")
    expect(pick.locator("button")).to_have_count(0)
    assert not errors, errors


def test_the_settings_menu_fits_a_phone_and_shows_only_what_the_bot_serves(app):
    """On a phone Settings is a sheet docked to the bottom: a row per page
    (Notifications and Models where the bot serves them, how to install the
    app, and the tour), how this browser reaches Tacitus under them, each
    control a finger's 44px. A
    row opens its page in place with Back focused; Back and Escape come back
    to the menu on the row they left, and Escape there closes it. With no
    page served the menu holds how to install and the tour."""
    from playwright.sync_api import expect
    page, _stub, errors = app(viewport={"width": 390, "height": 844}, settings=True, push=True, subscriptions=SUBS,
                              context={"has_touch": True, "is_mobile": True, "device_scale_factor": 3})
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    dlg = page.locator("#settings")
    expect(page.locator(SHOWN_ITEMS)).to_have_text(["Notifications", "Install as an app", "Models", "How Tacitus works"])
    expect(page.locator("#settings-title")).to_have_text("Settings")
    expect(page.locator("#settings-back")).to_be_hidden()
    expect(page.locator("#settings-conn")).to_have_text("Connected on your own network.")
    wait_for(lambda: page.evaluate("Math.round($('settings').getBoundingClientRect().bottom) === innerHeight"))  # docked
    wait_for(lambda: page.evaluate(SETTINGS_SMALL), equals=[])
    for row, title, shown in (("go-notify", "Notifications", "#notify-kinds"), ("go-routing", "Models", "#settings-default")):
        page.click(f"#{row}")
        expect(page.locator("#settings-title")).to_have_text(title)
        expect(page.locator("#settings-back")).to_be_focused()
        expect(page.locator(shown).first).to_be_visible()
        expect(page.locator("#settings-menu")).to_be_hidden()
        wait_for(lambda: page.evaluate(SETTINGS_SMALL), equals=[], msg=title)
        wait_for(lambda: page.evaluate("$('settings').scrollWidth - $('settings').clientWidth"), equals=0)
        wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
        if row == "go-routing":   # Advanced opens with a tap; a tap on a "?" opens its note, and the sheet still fits
            expect(page.locator("#settings-rows")).to_be_hidden()
            summary = page.locator("#settings-advanced > summary")
            wait_for(lambda: summary.bounding_box()["height"] >= 44)
            summary.tap()
            expect(page.locator("#settings-rows li").first).to_be_visible()
            wait_for(lambda: page.evaluate(SETTINGS_SMALL), equals=[])
            page.locator("#settings-rows .s-help-btn").first.tap()
            expect(page.locator("#settings-rows .s-help").first).to_be_visible()
            wait_for(lambda: page.evaluate(SETTINGS_SMALL), equals=[])
            wait_for(lambda: page.evaluate("$('settings').scrollWidth - $('settings').clientWidth"), equals=0)
        if row == "go-notify":
            page.click("#settings-back")
        else:
            page.keyboard.press("Escape")
        expect(page.locator("#settings-title")).to_have_text("Settings")
        expect(page.locator(f"#{row}")).to_be_focused()
        expect(dlg).to_be_visible()
    page.keyboard.press("Escape")
    expect(dlg).to_be_hidden()
    assert not errors, errors
    page, _stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    expect(page.locator(SHOWN_ITEMS)).to_have_text(["Install as an app", "How Tacitus works"])
    assert not errors, errors


def test_notifications_say_where_they_go_and_whether_they_are_on_here(app):
    """The Notifications page names each browser that gets them by its push
    service's maker, this one as "This browser" with no Remove (its switch
    is above), the others with Remove. The menu's row and the hint beside
    Settings in the drawer say whether they are on here; blocked in the
    browser, the page says where to change it and the switch stays off."""
    import hashlib
    from playwright.sync_api import expect
    endpoint = "https://push.example.com/send/made-up"
    mine = hashlib.sha256(endpoint.encode()).hexdigest()[:16]
    subs = [dict(SUBS[0], id=mine), dict(SUBS[0], id="s2", host="web.push.apple.com"),
            dict(SUBS[0], id="s3", host="fcm.googleapis.com"), dict(SUBS[0], id="s4", host="updates.push.services.mozilla.com"),
            dict(SUBS[0], id="s5", host="wns2-par02p.notify.windows.com")]
    allowed = "Object.defineProperty(Notification, 'permission', { get: () => 'granted' });"  # headless Chromium says denied
    page, stub, errors = app(push=True, settings=True, subscriptions=subs, init=allowed)
    page.wait_for_selector("html[data-placed]", state="attached")
    hint = page.locator("#settings-hint")
    expect(hint).to_be_visible()  # this browser could get them, and does not
    expect(hint).to_have_attribute("title", "Notifications off")
    page.click("#open-settings")
    expect(page.locator("#notify-detail")).to_have_text("Off for this browser")
    page.click("#go-notify")
    expect(page.locator("#notify-here")).to_have_text("Notifications on this browser")
    expect(page.locator("#notify")).to_be_enabled()
    expect(page.locator("#notify-why")).to_be_hidden()
    expect(page.locator("#subs-title")).to_have_text("Where notifications go")
    rows = page.locator("#push-subs li")
    expect(rows.locator("span")).to_have_text([re.compile(f"^{re.escape(n)}, since \\S") for n in (
        "A browser", "An iPhone, iPad or Mac", "Chrome or Android", "Firefox", "Microsoft Edge")])
    expect(rows.locator("button")).to_have_count(5)
    # Subscribed here: its own row says so and has no Remove, and the hint goes.
    page.evaluate(f"S.push.sub = {{ endpoint: '{endpoint}' }}; notifyState(); listSubs();")
    expect(rows.first.locator("span")).to_have_text(re.compile(r"^This browser, since \S"))
    expect(rows.first.locator("button")).to_have_count(0)
    expect(hint).to_be_hidden()
    rows.nth(1).locator("button").click()
    expect(rows).to_have_count(4)
    wait_for(lambda: stub.revokes, equals=[{"id": "s2"}])
    page.click("#settings-back")
    expect(page.locator("#notify-detail")).to_have_text("On for this browser")
    wait_for(lambda: [t for t in page.locator("#settings").all_inner_texts() if JARGON.search(t)], equals=[])
    assert not errors, errors
    # Blocked: the reason, on the row and the page; the switch cannot turn them on.
    page, stub, errors = app(push=True, init="Object.defineProperty(Notification, 'permission', { get: () => 'denied' });")
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    expect(page.locator("#notify-detail")).to_have_text("Blocked in the browser settings")
    page.click("#go-notify")
    expect(page.locator("#notify-why")).to_have_text("Notifications are blocked for this site in the browser settings.")
    expect(page.locator("#notify-kinds")).to_be_hidden()  # the bot serves no notify page here
    assert not errors, errors


def test_notifications_in_settings_save_each_change_at_once(app):
    """With push on, Settings' Notifications page shows the switches and the
    quiet-hours choice as /settings/notify says. Each change posts its one
    key and the section redraws from the answer; a refusal stays on screen
    and the section shows what is saved. With no notify page the switches
    stay hidden; without push the menu has no Notifications."""
    from playwright.sync_api import expect
    page, stub, errors = app(settings=True, push=True)
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    page.click("#go-notify")
    expect(page.locator("#notify-settings")).to_be_visible()
    expect(page.locator("#notify-kinds")).to_be_visible()
    rows = page.locator("#notify-rows")
    switches = [rows.locator(f"input[name={n}]") for n in ("briefings", "replies", "rooms")]
    hold, send = rows.locator("input[name=quiet]").nth(0), rows.locator("input[name=quiet]").nth(1)
    for box in switches:
        expect(box).to_be_checked()
    expect(hold).to_have_value("queue")
    expect(hold).to_be_checked()
    switches[2].uncheck()
    expect(page.locator("#notify-note")).to_have_text("Saved.")
    send.check()
    wait_for(lambda: len(stub.notify_posts) == 2)
    assert stub.notify_posts == [{"rooms": False}, {"quiet": "send"}]
    wait_for(lambda: stub.notify, equals={"briefings": True, "replies": True, "rooms": False, "quiet": "send"})
    assert stub.settings_posts == []                     # the routing table is not saved with it
    # a refusal: the bot's words stay, and the choice goes back to what is saved
    page.evaluate("document.querySelector('#notify-rows input[value=queue]').value = 'later'")
    expect(hold).to_be_enabled()  # the last save answered: the section takes one save at a time
    hold.click()  # not check(): the refusal puts the saved choice back, maybe before check() looks
    expect(page.locator("#notify-note")).to_have_text(
        'Not saved: Quiet hours take "Hold until morning" or "Send anyway".')
    expect(send).to_be_checked()
    wait_for(lambda: [t for t in page.locator("#notify-settings").all_inner_texts() if JARGON.search(t)], equals=[])
    page.click("#settings button[type=submit]")
    page.click("#open-settings")                          # opened again: what the bot holds
    page.click("#go-notify")
    expect(switches[2]).not_to_be_checked()
    expect(send).to_be_checked()
    assert errors == ["Failed to load resource: the server responded with a status of 400 (Bad Request)"]
    # only the notify page: no Models
    page, _stub, errors = app(settings=["notify"], push=True)
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    expect(page.locator(SHOWN_ITEMS)).to_have_text(["Notifications", "Install as an app", "How Tacitus works"])
    page.click("#go-notify")
    expect(page.locator("#notify-kinds")).to_be_visible()
    assert not errors, errors
    # push off: no Notifications, the Models page still there
    page, _stub, errors = app(settings=True)
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    expect(page.locator(SHOWN_ITEMS)).to_have_text(["Install as an app", "Models", "How Tacitus works"])
    page, _stub, errors = app(settings=["notify"])
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    expect(page.locator(SHOWN_ITEMS)).to_have_text(["Install as an app", "How Tacitus works"])
    assert not errors, errors


DETAILS_REPLY = ("Tuesday at 2:00 works for both of you.\n\n---\n*EA · opus: 11s · 10% session*"
                 "\n\n─────\n:calendar: propose-meeting (duration=30) → 3 options /1.7s")


def test_a_read_of_a_switch_that_answers_after_the_owner_flipped_it_never_turns_it_back(app):
    """Settings reads the switch as it opens; the owner flips it before that
    read answers. The read, older than the save, leaves the switch and the
    open conversation as the save left them."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(details=False, setup=lambda stub: stub.slow.update({"GET /settings/details": [0, 1.0]}))
    ask = stub.add(W.MAIN, "Find a time for the review", author="owner")
    stub.add(W.MAIN, DETAILS_REPLY, thread_key=ask["thread_key"])
    page.goto(page.url.split("#")[0] + f"#/{W.MAIN}/{ask['thread_key']}")
    expect(page.locator("#messages .msg.bot").first).to_contain_text("Tuesday at 2:00 works for both of you.")
    box = page.locator("#show-details")
    with page.expect_event("requestfinished", lambda r: r.method == "GET" and r.url.endswith("/settings/details")):
        page.locator("#open-settings").click()   # its read answers a second from now
        page.locator("#details-row").click()
        expect(box).to_be_checked()
        wait_for(lambda: stub.details_posts == [{"on": True}])
    frames(page)
    expect(box).to_be_checked()  # main's app turned it off again here
    settled(page)
    expect(box).to_be_checked()
    page.locator("#settings-close").click()
    expect(page.locator("#messages")).to_contain_text("EA · opus: 11s")
    assert not errors, errors


def test_agent_and_model_details_stay_out_of_a_reply_until_the_switch_shows_them(app):
    """With the bot's "Show agent and model details" off, a reply shows its
    words without the line that names the model and the time, or the
    scheduler's tool trace, and a trace posted on its own shows nothing.
    The switch in the Settings menu saves at once and draws the open
    conversation again with them; the next visit starts with them. A bot
    with no such switch leaves every reply whole."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(details=False)
    ask = stub.add(W.MAIN, "Find a time for the review", author="owner")
    stub.add(W.MAIN, DETAILS_REPLY, thread_key=ask["thread_key"])
    stub.add(W.MAIN, "─────\n:calendar: solve → ok /0.4s", thread_key=ask["thread_key"])
    page.goto(page.url.split("#")[0] + f"#/{W.MAIN}/{ask['thread_key']}")
    reply = page.locator("#messages .msg.bot").first
    expect(reply).to_contain_text("Tuesday at 2:00 works for both of you.")
    expect(page.locator("#messages")).not_to_contain_text("opus: 11s")
    expect(page.locator("#messages")).not_to_contain_text("propose-meeting")
    expect(page.locator("#messages .msg.bot:visible")).to_have_count(1)  # the trace alone is hidden
    page.locator("#open-settings").click()
    row, box = page.locator("#details-row"), page.locator("#show-details")
    expect(row.locator(".s-label")).to_have_text("Show agent and model details")
    wait_for(lambda: not JARGON.search(row.inner_text()), msg=row.inner_text())
    expect(box).not_to_be_checked()
    row.click()
    expect(box).to_be_checked()
    wait_for(lambda: stub.details_posts == [{"on": True}])
    page.locator("#settings-close").click()
    expect(page.locator("#messages")).to_contain_text("EA · opus: 11s")
    expect(page.locator("#messages")).to_contain_text("solve")
    expect(page.locator("#messages .msg.bot:visible")).to_have_count(2)
    page.reload()
    expect(page.locator("#messages")).to_contain_text("propose-meeting")
    assert not errors, errors
    # a bot without the switch: no row, and every reply whole
    page, stub, errors = app()
    ask = stub.add(W.MAIN, "Find a time", author="owner")
    stub.add(W.MAIN, DETAILS_REPLY, thread_key=ask["thread_key"])
    page.goto(page.url.split("#")[0] + f"#/{W.MAIN}/{ask['thread_key']}")
    expect(page.locator("#messages")).to_contain_text("opus: 11s")
    page.locator("#open-settings").click()
    expect(page.locator("#details-row")).to_be_hidden()
    assert not errors, errors


def test_the_quick_answers_switch_saves_at_once_and_shows_only_where_the_bot_serves_it(app):
    """"Answer done, cancel and try again at once" in the Settings menu
    reads the bot's switch, says what it does in plain words, and a tap
    saves it at once; the menu reads it again when it opens. A bot that
    serves no such page shows no row."""
    from playwright.sync_api import expect
    page, stub, errors = app(quick=True)
    page.wait_for_selector("html[data-placed]", state="attached")
    page.locator("#open-settings").click()
    row, box = page.locator("#quick-row"), page.locator("#quick")
    expect(row.locator(".s-label")).to_have_text("Answer done, cancel and try again at once")
    wait_for(lambda: not JARGON.search(row.inner_text()), msg=row.inner_text())
    expect(box).to_be_checked()
    row.click()
    expect(box).not_to_be_checked()
    wait_for(lambda: stub.quick_posts == [{"on": False}])
    page.locator("#settings-close").click()
    page.locator("#open-settings").click()
    expect(box).not_to_be_checked()
    settled(page)
    expect(box).not_to_be_checked()
    assert not errors, errors
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    page.locator("#open-settings").click()
    expect(page.locator("#tour-again")).to_be_visible()
    expect(page.locator("#quick-row")).to_be_hidden()
    assert not errors, errors


# ── Meeting transcripts (docs/transcripts.md, Settings) ───────────────

TRANSCRIPTS = {"folders": [{"path": "~/Documents/Zoom", "problem": ""},
                           {"path": "~/Downloads/Recorder", "problem": "Tacitus cannot read ~/Downloads/Recorder: permission denied."}],
               "auto_import": False}
TR_WIDTHS = {382: 800, 594: 820, 669: 820, 951: 700, 1280: 820}


@pytest.mark.parametrize("width", list(TR_WIDTHS))
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_meeting_transcripts_lists_adds_removes_and_picks_how_new_ones_come(app, width, scheme):
    """Settings, Meeting transcripts: one row with the folders named so far
    (each with its problem and Remove), a field that adds one, and Ask me
    first or Import at once. Each change is one save the bot applies as the
    owner's; a refusal shows its sentence under the row. It fits the width,
    and on a touch screen each control is a finger's 44px."""
    from playwright.sync_api import expect
    touch = {"has_touch": True, "is_mobile": True, "device_scale_factor": 2} if width < 1000 else {}
    page, stub, errors = app(viewport={"width": width, "height": TR_WIDTHS[width]}, transcripts=TRANSCRIPTS,
                             context={"color_scheme": scheme, **touch})
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    page.click("#go-transcripts")
    expect(page.locator("#settings-title")).to_have_text("Meeting transcripts")
    rows = page.locator("#tr-list li")
    expect(rows.locator(".tr-path")).to_have_text(["~/Documents/Zoom", "~/Downloads/Recorder"])
    expect(rows.nth(1).locator(".tr-problem")).to_have_text("Tacitus cannot read ~/Downloads/Recorder: permission denied.")
    expect(page.locator("#tr-rows input[value='ask']")).to_be_checked()
    page.fill("#tr-path", "~/Documents/Notes")
    page.click("#tr-go")
    wait_for(lambda: stub.transcript_posts[-1:], equals=[{"add": "~/Documents/Notes"}])
    expect(rows.locator(".tr-path")).to_have_text(["~/Documents/Zoom", "~/Downloads/Recorder", "~/Documents/Notes"])
    expect(page.locator("#tr-path")).to_have_value("")
    expect(page.locator("#tr-note")).to_have_text("Saved.")
    page.fill("#tr-path", "~/.private-notes")
    page.press("#tr-path", "Enter")  # Enter adds, and leaves Settings open
    expect(page.locator("#tr-note")).to_have_text("Not saved: That is a hidden folder. Name a folder you can see in Finder or Files.")
    expect(page.locator("#tr-path")).to_have_value("~/.private-notes")
    expect(page.locator("#settings")).to_be_visible()
    rows.nth(1).get_by_role("button", name="Stop watching ~/Downloads/Recorder").click()
    wait_for(lambda: stub.transcript_posts[-1], equals={"remove": "~/Downloads/Recorder"})
    expect(rows.locator(".tr-path")).to_have_text(["~/Documents/Zoom", "~/Documents/Notes"])
    page.click("#tr-rows label:has-text('Import at once')")
    wait_for(lambda: stub.transcript_posts[-1], equals={"auto": True})
    expect(page.locator("#tr-rows input[value='auto']")).to_be_checked()
    assert stub.transcripts["auto_import"] is True
    wait_for(lambda: page.evaluate("$('settings').scrollWidth - $('settings').clientWidth"), equals=0)
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    if touch:
        settled(page)
        wait_for(lambda: page.evaluate(SETTINGS_SMALL), equals=[])
    page.click("#settings-back")
    expect(page.locator("#go-transcripts")).to_be_focused()
    assert errors == ["Failed to load resource: the server responded with a status of 400 (Bad Request)"]


def test_meeting_transcripts_shows_no_folder_yet_and_stops_at_ten(app):
    from playwright.sync_api import expect
    page, stub, errors = app(transcripts={"folders": [], "auto_import": True})
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    page.click("#go-transcripts")
    expect(page.locator("#tr-list")).to_have_text("No folder yet.")
    expect(page.locator("#tr-rows input[value='auto']")).to_be_checked()
    for i in range(10):
        page.fill("#tr-path", f"~/Recordings/{i}")
        page.click("#tr-go")
        expect(page.locator("#tr-list .tr-path")).to_have_count(i + 1)
    expect(page.locator("#tr-path")).to_be_disabled()
    expect(page.locator("#tr-go")).to_be_disabled()
    assert not errors, errors


def test_meeting_transcripts_shows_only_where_the_bot_serves_it(app):
    from playwright.sync_api import expect
    page, _stub, errors = app(settings=True)
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    expect(page.locator("#settings-menu .s-item:visible .s-label")).not_to_contain_text(["Meeting transcripts"])
    expect(page.locator("#go-transcripts")).to_be_hidden()
    assert not errors, errors


def test_pair_a_browser_clears_its_link_and_paired_browsers_removes_one(app):
    """Settings, Pair a browser shows a link that leaves the page with the
    dialog. Paired browsers lists each browser paired with a one-time code,
    Remove asks first and sends that browser alone, and the browsers paired
    with the token are one row with the way to sign them all out. The
    composer sends no text that holds a pairing link."""
    from playwright.sync_api import expect
    now = __import__("time").time()

    def setup(stub):
        stub.paired = [{"id": "aaaa0000aaaa0000", "label": "Safari on iPhone", "created": now - 600, "seen": now - 60,
                        "via": "Settings", "parent": "", "this": False},
                       {"id": "bbbb1111bbbb1111", "label": "Firefox on Linux", "created": now - 9000, "seen": now - 300,
                        "via": "the command", "parent": "", "this": False}]
    page, stub, errors = app(setup=setup)
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    page.click("#pair-once-open")
    link = wait_for(lambda: page.input_value("#once-link"), 5)
    wait_for(lambda: stub.pair_codes_made, equals=1)
    assert "#tp=" in link
    wait_for(lambda: page.evaluate("$('once-qr').width") > 0)
    page.click("#pair-once button[type=submit]")
    wait_for(lambda: page.input_value("#once-link") == "" and page.evaluate("$('once-qr').width") == 0
             and not page.evaluate("$('pair-once').open") and page.evaluate("$('once-note').textContent") == "")
    # Escape closes it the same way
    page.click("#open-settings")
    page.click("#pair-once-open")
    wait_for(lambda: page.input_value("#once-link"), 5)
    page.keyboard.press("Escape")
    wait_for(lambda: not page.evaluate("$('pair-once').open") and page.input_value("#once-link") == "")
    # the composer: a pairing link is never sent
    page.fill("#text", f"here it is {link}")
    page.keyboard.press("Enter")
    expect(page.locator("#composer-note")).to_contain_text("Not sent: this holds a pairing link")
    expect(page.locator("#text")).to_have_value(f"here it is {link}")
    assert stub.posts == []
    page.fill("#text", "")
    # the list
    page.click("#open-settings")
    page.click("#paired-open")
    rows = page.locator("#paired-list li")
    expect(rows).to_have_count(3)
    expect(rows.nth(0)).to_contain_text("Safari on iPhone, paired")
    expect(rows.nth(1)).to_contain_text("from the command")
    expect(rows.nth(2)).to_contain_text("signed in with the sign-in code from the file show as one")
    expect(rows.nth(2)).to_contain_text("/made/up/webchat-pair.token")
    expect(rows.nth(2).locator("button")).to_have_count(0)
    for words in page.locator("#paired p, #paired h2, #paired li").all_inner_texts():  # settled: the three rows are drawn
        assert not JARGON.search(words.replace("webchat-pair.token", "")), words
    asked = []
    page.on("dialog", lambda d: (asked.append(d.message), d.accept()))
    rows.nth(0).locator("button").click()
    wait_for(lambda: stub.paired_removed, equals=["aaaa0000aaaa0000"])
    expect(page.locator("#paired-list li")).to_have_count(2)
    assert asked and "Remove Safari on iPhone?" in asked[0]
    assert not errors, errors


def test_a_browser_paired_with_a_code_removes_only_itself_and_makes_no_code(app):
    """In a browser that signed in with a one-time code, Settings offers no
    Pair a browser, and Paired browsers has Remove on this browser's row alone."""
    from playwright.sync_api import expect
    now = __import__("time").time()

    def setup(stub):
        stub.code_paired = True
        stub.paired = [{"id": "aaaa0000aaaa0000", "label": "Safari on iPhone", "created": now - 600, "seen": now - 60,
                        "via": "Settings", "parent": "", "this": True},
                       {"id": "bbbb1111bbbb1111", "label": "Firefox on Linux", "created": now - 9000, "seen": now - 300,
                        "via": "the command", "parent": "", "this": False}]
    page, _stub, errors = app(setup=setup)
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    expect(page.locator("#pair-once-open")).to_be_hidden()
    page.click("#paired-open")
    rows = page.locator("#paired-list li")
    expect(rows).to_have_count(3)
    expect(rows.nth(0)).to_contain_text("(this browser)")
    expect(rows.nth(0).locator("button")).to_have_count(1)
    expect(rows.nth(1).locator("button")).to_have_count(0)
    assert not errors, errors


def test_paired_browsers_shows_only_in_the_owners_own_web_chat(app):
    from playwright.sync_api import expect
    page, _stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    expect(page.locator("#go-home, #install-row").first).to_be_visible()
    expect(page.locator("#paired-open")).to_be_hidden()
    expect(page.locator("#pair-once-open")).to_be_hidden()
    assert not errors, errors
