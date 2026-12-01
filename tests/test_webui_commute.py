"""The commute card on Home in the web app, as a person sees it
(docs/webchat.md, The commute): nothing when the bot says it does not show;
three choices under the greeting and the sky and above Left for you, each
with its control; a ready file handed to the share sheet inside the tap
itself (iOS refuses a share that a slow request came before); a choice with
no file ready made at the tap, a plain waiting line, and a second tap on
"Ready: open in Claude"; Not today; the line after a send that says where
the work order goes; and the card at a folded and an open phone's widths in
both themes. Every word is the bot's own (commute.card over a made-up
record, tests/test_commute.py)."""
from __future__ import annotations

import re
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
from test_sky import NOON, state, tile  # noqa: E402
from webui_browser import SIDEWAYS, app, browser, stub_factory, wait_for  # noqa: E402,F401  (the fixtures)

sys.path.insert(0, str(TESTS.parent / "preprocessor"))
import commute as C  # noqa: E402
import home_screen as H  # noqa: E402

DAY = date(2026, 12, 1)  # a Tuesday
PHONE_CTX = {"timezone_id": "America/Denver", "has_touch": True, "is_mobile": True}
LINES = ("Your points for 2 letters: Dana Reyes and Lee Park. About 10 minutes.",
         "3 answers people are waiting for. About 6 minutes.",
         "You have moved Budget form 2 times. Do it, pass it on, or drop it?")
KINDS = ("letter_points", "answers", "put_off")
BODY = "# Commute: Your points for 2 letters\n\n## For Claude: how to run this conversation\n"
CFG = {"days": C.DAYS, "from": "05:00", "until": "11:00", "minutes": 15}
# The share sheet, stubbed: each share records whether it ran inside the
# tap (a capture listener on the window sets the mark before the button's
# own handler, a bubble listener clears it after) and the files it took.
SHARE = ("window.__shared = []; window.__tap = false;"
         "addEventListener('click', () => { window.__tap = true; }, true);"
         "addEventListener('click', () => { window.__tap = false; });"
         "Object.defineProperty(navigator, 'canShare', { value: (d) => Boolean(d && d.files), configurable: true });"
         "Object.defineProperty(navigator, 'share', { value: (d) => {"
         " window.__shared.push({ tap: window.__tap, files: d.files.map((f) => [f.name, f.size]) });"
         " return Promise.resolve(); }, configurable: true });")


@pytest.fixture(autouse=True)
def pinned(monkeypatch):
    monkeypatch.setattr(C, "_zone", lambda: F.ZONE)
    with F.on(DAY):
        yield


def at(hour, minute=0) -> float:
    return datetime(DAY.year, DAY.month, DAY.day, hour, minute, tzinfo=F.ZONE).timestamp()


def fid(n: int) -> str:
    return f"owner-commute-made-up-file-{n}"


def card(states=("prepared",) * 3, files=(True, True, True), at_tap=(False,) * 3, now=None) -> dict:
    """The card as commute.card draws it over a made-up record of today's
    three choices."""
    commutes = {}
    for n, (st, f, tap) in enumerate(zip(states, files, at_tap), 1):
        cid = f"commute-{DAY.isoformat()}-{n}"
        commutes[cid] = {"id": cid, "day": DAY.isoformat(), "kind": KINDS[n - 1], "line": LINES[n - 1],
                         "state": st, "items": [], "at_tap": tap,
                         **({"file": {"id": fid(n), "name": f"commute-{KINDS[n - 1]}-{DAY}.claude.md",
                                      "mimetype": "text/markdown", "size": len(BODY)}} if f else {})}
    rec = {"days": {DAY.isoformat(): {"batches": list(commutes)}}, "commutes": commutes}
    return C.card(at(7, 30) if now is None else now, rec, CFG)


def home(commute=None, now=None) -> dict:
    """Home at 7:30 in the morning with the sky beside the day, as the bot
    builds it, and the commute card where build places it."""
    import webui_stub_server as W
    src = F.sources("normal", dm=W.DM, main=W.MAIN)
    src.now = at(7, 30) if now is None else now
    src.checkin = {"prev": at(6, 50), "last": src.now}
    src.commute = commute or {}
    src.cases = []  # no work cases: the case store is not read
    p = H.build(src)
    p["sky"] = tile(NOON, state("sky"))
    return p


def served(stub) -> None:
    for n in (1, 2, 3):
        stub.files[fid(n)] = (f"commute-{KINDS[n - 1]}-{DAY}.claude.md", "text/markdown", BODY.encode())


def open_home(app, payload, width=390, scheme="light", init=SHARE):
    page, stub, errors = app(home=payload, viewport={"width": width, "height": 900},
                             context={**PHONE_CTX, "color_scheme": scheme}, init=init)
    served(stub)
    return page, stub, errors


def test_no_card_when_the_bot_says_it_does_not_show(app):
    from playwright.sync_api import expect
    for c in (None, {**card(), "show": False}):
        p = home()
        p["commute"] = c
        page, _stub, errors = open_home(app, p)
        expect(page.locator(".h-greet")).to_be_visible()
        expect(page.locator(".h-commute")).to_have_count(0)
        assert not errors, errors
    assert home(card(now=at(11, 0)))["commute"] is None  # after the window the bot sends none


def test_three_choices_sit_under_the_greeting_and_the_sky_and_above_left_for_you(app):
    from playwright.sync_api import expect
    page, stub, errors = open_home(app, home(card()))
    box = page.locator(".h-commute")
    expect(box.locator("h2")).to_have_text("For your commute")
    expect(box).to_contain_text("About 15 minutes with Claude. Pick one. Tacitus does the work after.")
    expect(box.locator("li")).to_have_count(3)
    for i, text in enumerate(LINES):
        li = box.locator("li").nth(i)
        expect(li.locator("p").first).to_have_text(text)
        expect(li.get_by_role("button")).to_have_text("Send to Claude")
    expect(box.get_by_role("button", name="Not today")).to_be_visible()
    top = lambda sel: page.locator(sel).first.bounding_box()["y"]  # noqa: E731
    left = page.locator(".h-card", has=page.locator("h2", has_text=re.compile(r"^Left for you")))
    wait_for(lambda: top(".h-greet") < top(".h-commute") and top(".h-sky") < top(".h-commute") < left.bounding_box()["y"])
    assert stub.commute_posts == []  # drawing the card asks the bot for nothing
    assert not errors, errors


def test_a_ready_file_goes_to_the_share_sheet_inside_the_tap(app):
    from playwright.sync_api import expect
    page, stub, errors = open_home(app, home(card()))
    started = card(states=("prepared", "started", "prepared"))
    stub.commute_answer = lambda body: (stub.set_home(home(started)), {"ok": True, "said": "On your commute: x"})[1]
    btn = page.locator(".h-commute li").nth(1).get_by_role("button")
    expect(btn).to_have_text("Send to Claude")
    btn.click()
    wait_for(lambda: page.evaluate("window.__shared.length"))
    wait_for(lambda: page.evaluate("window.__shared"), equals=[{"tap": True, "files": [[f"commute-answers-{DAY}.claude.md",
                                                                          len(BODY)]]}])
    wait_for(lambda: stub.commute_posts)
    assert stub.commute_posts == [{"act": "start", "batch": 2}]  # recorded after the share, never before it
    expect(page.locator(".h-commute .h-said")).to_have_text(f"On your commute: {LINES[1]}")
    assert not errors, errors


def test_with_no_file_ready_the_tap_waits_then_a_second_tap_shares(app):
    from playwright.sync_api import expect
    page, stub, errors = open_home(app, home(card(files=(True, False, True))))
    made = card(files=(True, True, True), at_tap=(False, True, False))
    stub.commute_delay = 0.8

    def answer(body):
        if body["act"] == "prepare":
            stub.set_home(home(made))
            return {"ok": True, "file": made["lines"][1]["file"]}
        return {"ok": True}
    stub.commute_answer = answer
    li = page.locator(".h-commute li").nth(1)
    expect(li.get_by_role("button")).to_have_text("Send to Claude")
    li.get_by_role("button").click()
    expect(li.get_by_role("status")).to_have_text("Getting it ready. This takes a few seconds.")
    expect(li.get_by_role("button")).to_have_count(0)
    wait_for(lambda: stub.commute_posts, equals=[{"act": "prepare", "batch": 2}])
    ready = li.get_by_role("button")
    expect(ready).to_have_text("Ready: open in Claude")
    wait_for(lambda: page.evaluate("window.__shared"), equals=[])  # no share iOS would refuse after the wait
    ready.click()
    wait_for(lambda: page.evaluate("window.__shared.length"))
    wait_for(lambda: page.evaluate("window.__shared")[0]["tap"] is True)
    wait_for(lambda: len(stub.commute_posts) == 2)
    assert stub.commute_posts[1] == {"act": "start", "batch": 2}
    assert not errors, errors


def test_not_today_hides_the_card(app):
    from playwright.sync_api import expect
    page, stub, errors = open_home(app, home(card()))
    stub.commute_answer = lambda body: (stub.set_home(home(None)),
                                        {"ok": True, "said": "Not today. The list comes back tomorrow."})[1]
    page.locator(".h-commute").get_by_role("button", name="Not today").click()
    expect(page.locator(".h-commute")).to_have_count(0)
    expect(page.locator("#toast")).to_have_text("Not today. The list comes back tomorrow.")
    wait_for(lambda: stub.commute_posts, equals=[{"act": "not_today", "batch": 0}])
    wait_for(lambda: page.evaluate("window.__shared"), equals=[])
    assert not errors, errors


def test_once_sent_the_card_says_where_the_work_order_goes(app):
    from playwright.sync_api import expect
    page, stub, errors = open_home(app, home(card(states=("started", "prepared", "prepared"), now=at(8, 0)),
                                             now=at(8, 0)))
    box = page.locator(".h-commute")
    expect(box.locator("p")).to_have_text([f"On your commute: {LINES[0]}",
                                           "When you arrive, copy Claude's work order and paste it into Ask Tacitus."])
    expect(box.get_by_role("button")).to_have_count(0)
    assert not errors, errors


# The share sheet held open: the test answers it (window.__answer), or the
# page goes away first, as when iOS leaves for the Claude app.
HELD = ("window.__shared = []; window.__tap = false;"
        "addEventListener('click', () => { window.__tap = true; }, true);"
        "addEventListener('click', () => { window.__tap = false; });"
        "Object.defineProperty(navigator, 'canShare', { value: (d) => Boolean(d && d.files), configurable: true });"
        "Object.defineProperty(navigator, 'share', { value: (d) => new Promise((res, rej) => {"
        " window.__shared.push({ tap: window.__tap }); window.__answer = { res, rej }; }), configurable: true });")
HIDE = ("() => { Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });"
        " document.dispatchEvent(new Event('visibilitychange')); }")
LEAVE = "() => dispatchEvent(new PageTransitionEvent('pagehide', { persisted: false }))"
CANCEL = "() => window.__answer.rej(new DOMException('Share canceled', 'AbortError'))"
START = {"act": "start", "batch": 1}


@pytest.mark.parametrize("how, starts", [
    ("resolve", 1),        # the share answers: the start, once
    ("cancel", 0),         # he cancels the sheet, the page still in view: nothing
    ("hidden", 1),         # the phone leaves for Claude, the share never answers: sent as the page goes
    ("pagehide", 1),       # the page is put away while the share is open: the same
    ("both", 2),           # it goes, then the share answers too: sent twice, the bot's second a no-op
])
def test_the_start_is_recorded_when_the_share_answers_or_the_page_leaves_for_claude(app, how, starts):
    from playwright.sync_api import expect
    page, stub, errors = open_home(app, home(card()), init=HELD)
    btn = page.locator(".h-commute li").nth(0).get_by_role("button")
    expect(btn).to_have_text("Send to Claude")
    btn.click()
    wait_for(lambda: page.evaluate("window.__shared.length"))
    wait_for(lambda: page.evaluate("window.__shared"), equals=[{"tap": True}])
    page.wait_for_timeout(200)
    assert stub.commute_posts == []                         # nothing before the share answers or the page goes
    if how in ("hidden", "both"):
        page.evaluate(HIDE)
    if how == "pagehide":
        page.evaluate(LEAVE)
    if how in ("resolve", "both"):
        page.evaluate("() => window.__answer.res()")
    if how == "cancel":
        page.evaluate(CANCEL)
    if starts:
        wait_for(lambda: len(stub.commute_posts) == starts)
    page.wait_for_timeout(300)
    assert stub.commute_posts == [START] * starts
    if how == "cancel":
        expect(page.locator("#toast")).to_be_hidden()       # a cancel is not a failure
    assert not errors, errors


SIZES = """() => [...document.querySelectorAll('.h-commute button')]
  .filter((b) => b.getBoundingClientRect().height < 44).map((b) => b.textContent)"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [382, 390, 669, 951])
def test_the_card_holds_at_every_width_in_both_themes(app, width, scheme):
    from playwright.sync_api import expect
    page, stub, errors = open_home(app, home(card(files=(True, False, True))), width=width, scheme=scheme)
    box = page.locator(".h-commute")
    expect(box.locator("li").nth(0).get_by_role("button")).to_have_text("Send to Claude")
    wait_for(lambda: (b := box.bounding_box())["x"] >= 0 and b["x"] + b["width"] <= width)
    wait_for(lambda: page.evaluate(SIDEWAYS)[0], equals=0)
    wait_for(lambda: page.evaluate(SIZES), equals=[])
    assert not errors, errors


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
