"""The web app in a browser: signing in to an AI service again.

The card shows the link and the code of the sign-in that runs, at phone
width, with a Copy button and no code in the message the bot stored;
Settings > Models lists the AI services set up here, whether each is
signed in, and a button that asks for the card; the status light's button
asks for the same card. The bot's side is in tests/test_model_signin.py.
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_codex_signin as fake  # noqa: E402
import webui_stub_server as W  # noqa: E402
from plain_words import JARGON  # noqa: E402
from webui_browser import SIDEWAYS, app, browser, stub_factory, wait_for  # noqa: E402,F401

PHONE = {"width": 390, "height": 844}
TOUCH = {"has_touch": True, "is_mobile": True, "device_scale_factor": 3}
SMALL = {"width": 320, "height": 640}


def _live(card, **kw):
    """The bot's answer while the sign-in of `card` runs."""
    return {"signin": {"channel": card["channel"], "id": card["id"], "n": 1, "of": 1, "link": fake.LINK, "code": fake.CODE,
                       "until": time.time() + 14.5 * 60, "name": "Codex", "company": "OpenAI",
                       "help": "If the page takes no code, turn on device codes in the ChatGPT security settings first.",
                       **kw}}


def _card(stub, live="signin", lines=("Open the link, sign in and type the code.",)):
    value = {"nonce": "made-up", "thread_ts": "", "ea_channel": W.MAIN}
    ask = stub.add(W.MAIN, "connect Codex", author="owner")
    return stub.add(W.MAIN, "", thread_key=ask["thread_key"], kind="card", card={
        "kind": "signin", "title": ":lock: *Sign in to Codex*", "fields": [], "lines": list(lines), "body": "",
        "quoted": "", "actions": [{"id": "model_signin_cancel", "label": "Cancel", "value": value,
                                   "style": "danger", "word": "cancel"}],
        "select": None, "block_id": "", "footer": "", "fallback_text": "Sign in to Codex", "thread_ts": "",
        "ea_channel": W.MAIN, "content_fingerprint": "", "no_default": True, "live": live, "passing": []})


def _open(app, viewport=PHONE, setup=None, **kw):
    cards = []

    def ready(stub):
        cards.append(_card(stub))
        stub.serve_page("signin-live", _live(cards[0]))
        if setup:
            setup(stub)
    page, stub, errors = app(viewport=viewport, context={**TOUCH, "permissions": ["clipboard-read", "clipboard-write"]},
                             setup=ready, **kw)
    wait_for(lambda: page.evaluate("S.ready && S.placed"))
    page.evaluate("([c, k]) => goTo(hashFor(c, k))", [W.MAIN, cards[0]["thread_key"]])
    page.wait_for_selector("#messages .signin")
    return page, stub, errors, cards[0]


def test_the_card_shows_the_link_and_a_large_code_with_copy_at_phone_width(app):
    from playwright.sync_api import expect
    page, stub, errors, card = _open(app)
    part = page.locator("#messages .signin")
    link = part.get_by_role("link", name="Open OpenAI")
    expect(link).to_have_attribute("href", fake.LINK)
    expect(link).to_have_attribute("target", "_blank")
    wait_for(lambda: {"noopener", "noreferrer"} <= set(link.get_attribute("rel").split()))
    code = part.locator(".signin-code code")
    expect(code).to_have_text(fake.CODE)
    wait_for(lambda: float(code.evaluate("(e) => getComputedStyle(e).fontSize").removesuffix("px")) >= 24)
    expect(part.locator(".signin-left")).to_have_text("It works for 15 more minutes.")
    copy = part.get_by_role("button", name="Copy")
    for control in (link, copy):
        wait_for(lambda c=control: c.bounding_box()["height"] >= 40)
    copy.click()
    wait_for(lambda: page.evaluate("navigator.clipboard.readText()"), equals=fake.CODE)
    expect(part.locator(".signin-care")).to_contain_text("Never type a code that someone sent you.")
    wait_for(lambda: not JARGON.search(part.inner_text()) and "—" not in part.inner_text())
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    wait_for(lambda: fake.CODE not in json.dumps(stub.messages))      # the stored card has no code
    page.locator('#messages [data-action="model_signin_cancel"]').click()
    wait_for(lambda: [c["action_id"] for c in stub.clicks], equals=["model_signin_cancel"])
    expect(page.locator("#messages .signin")).to_have_count(0)     # the settled card holds neither
    assert not errors, errors


def test_the_card_fits_a_small_phone(app):
    page, _stub, errors, _card = _open(app, viewport=SMALL)
    page.wait_for_selector("#messages .signin-code")

    def fits():
        box = page.locator("#messages .signin-code").bounding_box()
        return box["x"] >= 0 and box["x"] + box["width"] <= SMALL["width"]
    wait_for(fits)
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    assert not errors, errors


def test_a_code_that_could_not_be_read_offers_try_again_and_an_old_one_says_so(app):
    from playwright.sync_api import expect
    page, stub, _errors, card = _open(app, setup=lambda s: s.serve_page("signin-live", (503, "made-up trouble")))
    part = page.locator("#messages .signin")
    expect(part).to_contain_text("Could not get your code")
    stub.serve_page("signin-live", _live(card))
    part.get_by_role("button", name="Try again").click()
    expect(part.locator(".signin-code code")).to_have_text(fake.CODE)
    stub.serve_page("signin-live", {"signin": None})
    page.reload()
    expect(page.locator("#messages .signin")).to_have_text("This code no longer works.")
    stub.serve_page("signin-live", _live(card, until=time.time() - 1))
    page.reload()
    expect(page.locator("#messages .signin")).to_have_text("This code no longer works.")


def test_a_card_shows_no_code_of_another_card(app):
    """A card that a restart left behind, while another one's sign-in runs."""
    from playwright.sync_api import expect
    for other in ({"id": "w-another"}, {"channel": "C-another"}):
        page, _stub, _errors, _card = _open(app, setup=lambda s: s.serve_page(
            "signin-live", {"signin": {**s.pages["signin-live"]["signin"], **other}}))
        expect(page.locator("#messages .signin")).to_have_text("This code no longer works.")
        expect(page.get_by_role("link", name="Open OpenAI")).to_have_count(0)


def test_the_minutes_count_down_to_a_code_that_no_longer_works(app):
    from playwright.sync_api import expect
    page, _stub, _errors, _card = _open(app, setup=lambda s: s.pages["signin-live"]["signin"].update(
        until=time.time() + 8))
    expect(page.locator("#messages .signin-left")).to_have_text("It works for one more minute.")
    expect(page.locator("#messages .signin")).to_have_text("This code no longer works.", timeout=20000)
    expect(page.locator("#messages .signin-code")).to_have_count(0)


def test_a_device_that_may_press_no_card_button_gets_no_code(app):
    from playwright.sync_api import expect
    page, stub, _errors = app(viewport=PHONE, context=TOUCH,
                              setup=lambda s: s.serve_page("signin-live", _live(_card(s))))
    wait_for(lambda: page.evaluate("S.ready && S.placed"))
    page.evaluate("() => { S.me = { ...S.me, card_actions: false }; }")    # as /api/me answers a phone the owner did not allow
    page.evaluate("([c, k]) => goTo(hashFor(c, k))", [W.MAIN, stub.messages[-1]["thread_key"]])
    page.wait_for_selector('#messages [data-kind="signin"]')
    expect(page.locator("#messages .signin")).to_have_count(0)
    expect(page.locator("#messages")).not_to_contain_text(fake.CODE)


def _models(app, rows, **kw):
    page, stub, errors = app(viewport=PHONE, context=TOUCH, settings=True,
                             setup=lambda s: s.serve_page("signin", {"models": rows}), **kw)
    wait_for(lambda: page.evaluate("S.ready && S.placed"))
    page.evaluate("openSettings('routing')")
    return page, stub, errors


OUT = {"model": "codex", "name": "Codex", "works": True, "ok": False, "words": "Signed out.",
       "action": {"label": "Sign in again", "say": "connect Codex"}}
CLAUDE = {"model": "claude", "name": "Claude", "works": False, "ok": True, "words": "Signed in."}


def test_models_shows_each_ai_and_sign_in_again_asks_for_the_card(app):
    from playwright.sync_api import expect
    page, stub, errors = _models(app, [CLAUDE, OUT])
    rows = page.locator("#signin-rows li")
    expect(rows).to_have_count(2)
    expect(rows.nth(0)).to_have_text("ClaudeSigned in.")
    expect(rows.nth(1)).to_contain_text("Codex does the work")
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    rows.nth(1).get_by_role("button", name="Sign in again").click()
    wait_for(lambda: [m["text"] for m in stub.messages if m["author"] == "owner"][-1], equals="connect Codex")
    expect(page.locator("#settings")).to_be_hidden()
    assert not errors, errors


def test_settings_that_is_open_changes_when_the_light_does(app):
    from playwright.sync_api import expect
    page, stub, errors = _models(app, [CLAUDE, OUT])
    rows = page.locator("#signin-rows li")
    expect(rows.nth(1)).to_contain_text("Signed out.")
    stub.serve_page("signin", {"models": [CLAUDE, {**CLAUDE, "model": "codex", "name": "Codex", "works": True}]})
    stub.set_status({"level": "ok", "conditions": []})
    expect(rows.nth(1)).to_contain_text("Signed in.")
    expect(rows.nth(1).get_by_role("button")).to_have_count(0)
    assert not errors, errors


def test_with_claude_alone_the_sign_in_list_says_nothing_about_codex(app):
    from playwright.sync_api import expect
    page, _stub, errors = _models(app, [{**CLAUDE, "works": True, "ok": False, "step": "made-up step",
                                         "words": "Signed out. Sign in again at the computer:"}])
    part = page.locator("#signins")
    expect(part).to_be_visible()
    expect(part).to_contain_text("made-up step")
    expect(part).not_to_contain_text("Codex")
    expect(part.get_by_role("button", name="Copy")).to_be_visible()
    assert not errors, errors
