"""The web app in a browser: a bot that restarts (docs/webchat.md, The web
app).

A deploy takes the server away for a few seconds. A conversation opened in
that window shows a neutral "Reconnecting" line and loads by itself when the
server answers; it shows an error, with a Retry button, only after the app
has waited about 30 seconds (a refusal the bot gives at once, not a missing
server, shows at once).

The browser fixtures are in tests/webui_browser.py.
"""
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from webui_browser import app, browser, stub_factory  # noqa: E402,F401  (the fixtures and helpers)

THREAD_READ = re.compile(r"/threads/[^/?]+$")
OPEN = """async () => {
  for (const c of S.channels) {
    if (!S.threads.has(c.id) || S.threads.get(c.id).loading) await loadThreads(c.id);
    const p = (S.threads.get(c.id).list || []).find((x) => threadTitle(x).includes('Draft a reply'));
    if (p) return goTo(hashFor(c.id, threadOf(p)));
  }
}"""


def test_a_conversation_opened_while_the_server_is_away_loads_when_it_returns(app):
    from playwright.sync_api import expect
    page, stub, errors = app(context={"service_workers": "block"})
    page.wait_for_selector("html[data-placed]", state="attached")
    back = time.monotonic() + 8

    def away(route):
        if time.monotonic() < back:
            route.abort("connectionrefused")
        else:
            route.continue_()

    page.route(THREAD_READ, away)
    page.evaluate(OPEN)
    expect(page.locator("#messages .reconnecting")).to_have_text("Reconnecting...")
    seen = []
    while time.monotonic() < back:
        seen.append(page.locator("#messages").inner_text())
        time.sleep(0.5)
    assert not any("Could not load" in t for t in seen), seen
    expect(page.locator("#thread-title")).to_contain_text("Draft a reply", timeout=15000)
    page.wait_for_selector("#messages .msg")
    expect(page.locator("#messages .reconnecting")).to_have_count(0)
    assert not [e for e in errors if "Failed to load resource" not in e and "ERR_" not in e], errors


def test_an_error_has_a_retry_button(app):
    from playwright.sync_api import expect
    page, stub, errors = app(context={"service_workers": "block"})
    page.wait_for_selector("html[data-placed]", state="attached")
    page.route(THREAD_READ, lambda route: route.fulfill(status=500, json={"error": "boom"}))
    page.evaluate(OPEN)
    expect(page.locator("#messages .empty")).to_contain_text("Could not load the conversation: boom")
    page.unroute(THREAD_READ)
    page.click("#messages .retry-load")
    page.wait_for_selector("#messages .msg")
