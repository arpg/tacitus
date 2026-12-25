"""The web app in a browser: the names a person meets (docs/brand.md).

The bot sends the product's name and the assistant's in /api/me; the app's
files stay the same on every install, so the app puts the names in at run
time: the title, the Home Screen name, the menu's name, the label on the
assistant's messages, Ask <assistant>, the composer, the empty notes, and
a "Powered by" line when the product has a name of its own. The browser
keeps the last names, so the next start shows them before the bot answers.
With no brand from the bot, the app shows the engine's names as before.
The service worker's refusal page says the product's name too, which a
page of the signed app tells the worker.

The browser fixtures are in tests/webui_browser.py. Made-up names only.
"""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from webui_browser import (  # noqa: E402,F401
    WEBUI, _worker_state, app, browser, first_drawn, settled, stub_factory, wait_for,
)
import webui_stub_server as W  # noqa: E402

MARLOW = {"product": "Marlow", "assistant": "Marlow", "engine": "Tacitus",
          "powered_by": "Powered by Tacitus", "manifest": "brand.webmanifest"}

# Every word of the page, hidden parts and closed dialogs too, but the
# powered-by line: what the app would show anywhere it can.
PAGE_TEXT = """(() => {
  const copy = document.body.cloneNode(true);
  copy.querySelector('#powered-by').remove();
  return copy.textContent;
})()"""


def _branded(stub):
    stub.brand = dict(MARLOW)


def test_a_branded_install_shows_its_own_names_everywhere(app):
    from playwright.sync_api import expect
    page, stub, errors = app(setup=_branded, welcome=True)
    expect(page).to_have_title(re.compile(r"(^|\) )(.+ · )?Marlow$"))
    expect(page.locator("#welcome")).to_have_attribute("aria-label", "Welcome to Marlow")
    expect(page.locator("#welcome .w-hello")).to_have_text("Welcome to Marlow")
    # The welcome covers the app until it is closed: its own button closes it
    # once the page listens, where a key pressed too early is lost.
    page.click("#welcome-skip")
    expect(page.locator("#welcome")).to_be_hidden()
    page.wait_for_selector("html[data-placed]", state="attached")
    expect(page.locator("a.brand")).to_have_attribute("aria-label", "Marlow, go to Home")
    expect(page.locator("a.brand")).to_have_attribute("href", "#/home")
    expect(page.locator("a.brand span")).to_have_text("Marlow")
    expect(page.locator('meta[name="apple-mobile-web-app-title"]')).to_have_attribute("content", "Marlow")
    expect(page.locator("#powered-by")).to_have_text("Powered by Tacitus")
    expect(page.locator("#talk-name")).to_have_text("Chat")  # the place, not the name
    expect(page).to_have_title(re.compile(r"Chat · Marlow$"))
    # The Home Screen's name: the bot's own web manifest.
    expect(page.locator('link[rel="manifest"]')).to_have_attribute("href", "brand.webmanifest")
    named = "fetch(document.querySelector('link[rel=manifest]').href).then((r) => r.json())"
    wait_for(lambda: [page.evaluate(named)[k] for k in ("name", "short_name")], equals=["Marlow", "Marlow"])
    # The assistant's messages and the composer of a new conversation.
    first_drawn(page)
    expect(page.locator("#messages .msg:not(.own) .who").first).to_have_text("Marlow")
    page.goto(page.url.split("#")[0] + f"#/{W.MAIN}/+")
    expect(page.locator("#text")).to_have_attribute("placeholder", "Message Marlow")
    settled(page)
    wait_for(lambda: "Tacitus" not in page.evaluate(PAGE_TEXT) and "Marlow" in page.evaluate(PAGE_TEXT),
             msg="a surface still names the engine")
    assert not errors, errors


def test_the_next_start_shows_the_names_before_the_bot_answers(app):
    from playwright.sync_api import expect
    page, stub, errors = app(setup=_branded)
    page.wait_for_selector("html[data-placed]", state="attached")
    expect(page.locator("a.brand span")).to_have_text("Marlow")
    stub.slow["GET /me"] = [3.0]
    page.reload()
    # /api/me waits three seconds; the names the browser kept are there at once.
    expect(page.locator("a.brand span")).to_have_text("Marlow", timeout=1500)
    expect(page).to_have_title("Marlow", timeout=1500)
    assert not errors, errors


def test_without_a_brand_the_app_keeps_the_engine_s_names(app):
    from playwright.sync_api import expect
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    expect(page).to_have_title(re.compile(r"(^|\) )(Chat · )?Tacitus$"))
    expect(page.locator("a.brand span")).to_have_text("Tacitus")
    expect(page.locator("#powered-by")).to_be_hidden()
    expect(page.locator('link[rel="manifest"]')).to_have_attribute("href", "manifest.webmanifest")
    assert not errors, errors


# A scroll the browser had queued for the messages arrives after the app has
# stopped and taken them off the page.
LATE_SCROLL = """const put = Element.prototype.replaceChildren;
Element.prototype.replaceChildren = function (...kids) {
  const box = this === document.body && document.getElementById('messages');
  put.apply(this, kids);
  if (box) box.dispatchEvent(new Event('scroll'));
};"""


def test_the_refusal_page_names_the_product(app):
    """A file the bot did not sign stops the app on a page the service
    worker writes itself (bundle.js, refusal). It says the product's name:
    each start of the signed app tells the worker the name /api/me gave,
    and the worker keeps it beside the trusted manifest."""
    pytest.importorskip("cryptography")
    from playwright.sync_api import expect
    page, stub, errors = app(sign=True, setup=_branded)
    page.wait_for_selector("html[data-placed]", state="attached")
    wait_for(lambda: _worker_state(page, "trusted"), 15)
    page.reload()
    page.wait_for_selector("html[data-placed]", state="attached")
    wait_for(lambda: _worker_state(page, "product"), 15, equals="Marlow")
    stub.files_served["app.js"] = (WEBUI / "app.js").read_bytes() + b"\n// changed\n"
    page.add_init_script(LATE_SCROLL)
    page.reload()
    expect(page.locator("h1")).to_have_text("Marlow stopped", timeout=15000)
    expect(page).to_have_title("Marlow stopped")
    expect(page.locator("body")).to_contain_text("not the one your Marlow signed: app.js does not match it")
    expect(page.locator("body")).not_to_contain_text("Tacitus")
    assert not errors, errors


def test_the_app_code_that_reads_a_scroll_position_stops_on_a_stopped_page(app):
    """The refusal replaces the page body while timers and events of the app
    may still run (a slow machine runs them after it): none of the code
    that reads a pane's scroll position throws once the panes are gone."""
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    wait_for(lambda: page.evaluate("""() => {
      halt('stopped');
      const fails = [];
      for (const f of [drawRows, toBottom, nearBottom, closeToday]) { try { f(); } catch (e) { fails.push(`${f.name}: ${e.message}`); } }
      return fails;
    }"""), equals=[])
    assert not errors, errors
