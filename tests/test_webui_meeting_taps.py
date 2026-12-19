"""A meeting thread's two fixed notes in the web app, as a person sees them
(docs/webchat.md, The item unfolded): Reply with times on a reply whose
thread asks to meet, Send an invite on one whose record carries the time
they took. Each sits on its own row of the opened item, under what
Tacitus has and above the note box, never on the folded row; at the
folded phone's widths (382, 594, 669, 951) no row of buttons holds more
than three and nothing scrolls sideways. A tap sends the choice once and
the item shows its turn as a note's: "You tapped", Tacitus working, and
no second press while it works.

The bot's own code answers (tests/webui_stub_server.py, `home_src`,
`one_list`): Home, the items and the choices are home_screen's and
home_items' on made-up sources; Home's hooks.tap is recorded in
`tap_presses`. Made-up data only."""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
import home_items as I  # noqa: E402
import webui_stub_server as W  # noqa: E402
from webui_browser import app, browser, open_item, open_today, settled, stub_factory, wait_for  # noqa: E402,F401  (the fixtures)

CLOCK = {"timezone_id": F.ZONE_NAME}
# The owner's folded phone: its widths folded and open, and the inner
# screen's halves (docs/webchat.md, The web app).
WIDTHS = (382, 594, 669, 951)
MAIL = {"conv-r1": [{"id": "m-1", "from": {"name": "Sam Rivera", "address": "sam.rivera@example.org"},
                     "sent": "2026-11-20T15:00:00Z", "subject": "Seminar date",
                     "text": "Could you give the seminar in March?\nAny Thursday works for us."}]}
# The rows of buttons in an open item, by the top of each button: the most
# that share one row.
MOST_IN_A_ROW = """(block) => Math.max(0, ...[...block.querySelectorAll('.card-actions, .answer-picks')].map((row) => {
  const tops = {};
  for (const b of row.querySelectorAll(':scope > .btn, :scope > a.btn')) {
    if (!b.offsetParent) continue;
    const t = Math.round(b.getBoundingClientRect().top);
    tops[t] = (tops[t] || 0) + 1;
  }
  return Math.max(0, ...Object.values(tops));
}))"""


def _when(days: int) -> str:
    return datetime.fromtimestamp(F.at(14, 0, days), F.ZONE).replace(microsecond=0).isoformat()


def sources(sched: str, times=()):
    """One list's afternoon with response-r1's thread record set."""
    def src(tz=""):
        got = F.sources("normal", dm=W.DM, main=W.MAIN)
        got.one_list = True
        got.rows["response-r1"]["thread_brief"].update(scheduling=sched, offered_times=list(times))
        got.replies[0]["scheduling"] = sched
        return got
    return src


def taps_app(app, sched="request", times=(), width=390):
    from playwright.sync_api import expect
    phone = width < 600

    def setup(stub):
        stub.deeper_stored, stub.deeper_delay = False, None
        stub.mails = MAIL
        stub.home = stub.real_payload()
    page, stub, errors = app(home_src=sources(sched, times), one_list=True, setup=setup,
                             viewport={"width": width, "height": 844},
                             context={"has_touch": phone, "is_mobile": phone, **CLOCK})
    expect(page.locator("#live.on")).to_be_attached()
    open_today(page)
    expect(page.locator(".h-block[data-ref='reply:response-r1']")).to_be_visible()
    settled(page)
    return page, stub, errors


def opened(page, ref="reply:response-r1"):
    """The item's thread on the right (open_item): its pane."""
    return open_item(page, ref)


@pytest.mark.parametrize("width", WIDTHS)
def test_reply_with_times_has_its_own_row_and_no_row_holds_more_than_three(app, width):
    from playwright.sync_api import expect
    page, stub, errors = taps_app(app, width=width)
    block = page.locator(".h-block[data-ref='reply:response-r1']")
    block.locator(".h-menu").click()                                              # the row's menu
    expect(block.locator("[data-part='row'] .btn")).to_have_text(["Done", "Later", "No reply needed"])   # folded: no turn
    wait_for(lambda: block.get_by_role("button", name="Reply with times").count(), equals=0)
    row = block
    block = opened(page)
    expect(block.locator("[data-part='choices'] .btn")).to_have_text(["Reply with times", "Not mine"])
    times = block.locator("[data-part='choices'] .btn").first
    expect(times).to_have_class("btn primary")
    wait_for(lambda: (parts := block.locator(".h-body > [data-part]").evaluate_all(
        "(ns) => ns.filter((n) => n.childElementCount).map((n) => n.dataset.part)"))
        .index("brief") < parts.index("choices"))                               # under what Tacitus has
    expect(page.locator("#item-text")).to_be_visible()                           # the note: the thread's box, under it
    expect(block.locator("[data-part='acts'] .btn")).to_have_text(["Done", "Later", "No reply needed"])   # the row's, in the item
    settled(page)
    wait_for(lambda: 0 < block.evaluate(MOST_IN_A_ROW) <= 3)
    wait_for(lambda: (box := times.bounding_box())["height"] >= 36 and box["width"] >= 44)   # a thumb's target
    wait_for(lambda: page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
    wait_for(lambda: (stub.tap_presses, stub.note_presses, stub.acts), equals=([], [], []))  # opening starts nothing
    assert not errors, errors


def test_a_tap_sends_once_and_the_item_shows_its_turn_as_a_notes(app):
    from playwright.sync_api import expect
    page, stub, errors = taps_app(app, width=382)
    block = opened(page)
    block.get_by_role("button", name="Reply with times").click()
    wait_for(lambda: [a["choice"] for a in stub.acts], equals=["times"])
    # its turn in the item's thread, on show: the tap's words, then Tacitus at work
    expect(block.locator("#item-body .msg").last).to_contain_text(I.TAPS["times"])
    expect(block.locator(".i-busy")).to_have_text("Tacitus is working on it.")
    expect(block.get_by_role("button", name="Reply with times")).to_have_count(0)   # gone while it works
    ((info, which),) = stub.tap_presses
    assert which == "times" and info["lid"] == "response-r1" and info["key"] == "conv-r1"
    expect(block.locator(".h-note")).to_have_text("")                            # one line, the note's, not two
    wait_for(lambda: page.evaluate("document.body.classList.contains('talk')"), equals=False)  # he stays on Home
    wait_for(lambda: len(stub.tap_presses), equals=1)
    assert not errors, errors


def test_send_an_invite_shows_where_they_took_a_time_and_carries_it(app):
    from playwright.sync_api import expect
    when = _when(2)
    page, stub, errors = taps_app(app, "confirmation", [when], width=594)
    block = opened(page)
    expect(block.locator("[data-part='choices'] .btn")).to_have_text(["Send an invite", "Not mine"])
    expect(block.locator(".h-then")).to_have_text(I.INVITE_NEXT)
    expect(block.get_by_role("button", name="Reply with times")).to_have_count(0)
    wait_for(lambda: 0 < block.evaluate(MOST_IN_A_ROW) <= 3)
    block.get_by_role("button", name="Send an invite").click()
    wait_for(lambda: len(stub.tap_presses), equals=1)
    ((info, which),) = stub.tap_presses
    assert which == "invite" and info["time"] == when
    expect(block.locator("#item-body .msg").last).to_contain_text(I.TAPS["invite"])
    assert not errors, errors


def test_a_thread_with_no_meeting_has_neither(app):
    from playwright.sync_api import expect
    page, _stub, errors = taps_app(app, "none", width=951)
    block = opened(page)
    expect(page.locator("#item-text")).to_be_visible()
    expect(block.get_by_role("button", name="Reply with times")).to_have_count(0)
    expect(block.get_by_role("button", name="Send an invite")).to_have_count(0)
    assert not errors, errors
