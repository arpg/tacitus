"""The commute card on Home in the web app, as a person sees it
(docs/webchat.md, The commute): nothing when the bot says it does not show;
one folded line under Today's list, its title, which opens to three
choices, each with its control; a ready text copied to the clipboard inside the tap
itself (a phone lets a page write the clipboard only there), then the
bot's "Copied" line and the start; a choice with no text ready made at the
tap, the copy waiting on it within the same tap; a copy the phone refuses
showing a sheet with the text and Copy; Not today; the lines after a copy
that say where to paste and where the work order goes, with Copy again;
and the card at a folded and an open phone's widths in both themes. Every
word is the bot's own (commute.card over a made-up record,
tests/test_commute.py)."""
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
from webui_browser import SIDEWAYS, app, browser, open_today, stub_factory, wait_for  # noqa: E402,F401  (the fixtures)

sys.path.insert(0, str(TESTS.parent / "preprocessor"))
import commute as C  # noqa: E402
import home_screen as H  # noqa: E402

DAY = date(2026, 12, 1)  # a Tuesday
PHONE_CTX = {"timezone_id": "America/Denver", "has_touch": True, "is_mobile": True}
LINES = ("Your points for 2 letters: Dana Reyes and Lee Park. About 10 minutes.",
         "3 answers people are waiting for. About 6 minutes.",
         "You have moved Budget form 2 times. Do it, pass it on, or drop it?")
KINDS = ("letter_points", "answers", "put_off")
BODY = "TACITUS COMMUTE for Robin, Tue Dec 1: 3 answers people are waiting for.\n\nFOR CLAUDE: HOW TO RUN THIS TALK\n"
CFG = {"days": C.DAYS, "from": "05:00", "until": "11:00", "minutes": 15}
# The clipboard, stubbed: each write records whether it began inside the
# tap (a capture listener on the window sets the mark before the button's
# own handler, a bubble listener clears it after) and the text it took,
# from a string or from a clipboard item that waits on one. `refuse`
# makes every write fail, as a phone that does not let the page copy.
CLIP = ("window.__copied = []; window.__tap = false; window.__exec = 0;"
        "addEventListener('click', () => { window.__tap = true; }, true);"
        "addEventListener('click', () => { window.__tap = false; });"
        "window.ClipboardItem = class { constructor(d) { this.d = d; } getType(t) { return Promise.resolve(this.d[t]); } };"
        "const took = (tap, p) => p.then((t) => { window.__copied.push({ tap, text: t }); });"
        "Object.defineProperty(navigator, 'clipboard', { value: {"
        " writeText: (t) => (window.__refuse ? Promise.reject(new DOMException('no', 'NotAllowedError')) : took(window.__tap, Promise.resolve(t))),"
        " write: (items) => (window.__refuse ? Promise.reject(new DOMException('no', 'NotAllowedError'))"
        "   : took(window.__tap, items[0].getType('text/plain').then((b) => b.text()))) }, configurable: true });"
        "document.execCommand = () => { window.__exec += 1; return true; };")
REFUSE = CLIP + "window.__refuse = true;"


@pytest.fixture(autouse=True)
def pinned(monkeypatch):
    monkeypatch.setattr(C, "_zone", lambda: F.ZONE)
    with F.on(DAY):
        yield


def at(hour, minute=0) -> float:
    return datetime(DAY.year, DAY.month, DAY.day, hour, minute, tzinfo=F.ZONE).timestamp()


def fid(n: int) -> str:
    return f"owner-commute-made-up-file-{n}"


def card(states=("prepared",) * 3, files=(True, True, True), now=None) -> dict:
    """The card as commute.card draws it over a made-up record of today's
    three choices."""
    commutes = {}
    for n, (st, f) in enumerate(zip(states, files), 1):
        cid = f"commute-{DAY.isoformat()}-{n}"
        commutes[cid] = {"id": cid, "day": DAY.isoformat(), "kind": KINDS[n - 1], "line": LINES[n - 1],
                         "state": st, "items": [],
                         **({"file": {"id": fid(n), "name": f"commute-{KINDS[n - 1]}-{DAY}.txt",
                                      "mimetype": "text/plain; charset=utf-8", "size": len(BODY)}} if f else {})}
    rec = {"days": {DAY.isoformat(): {"batches": list(commutes)}}, "commutes": commutes}
    return C.card(at(7, 30) if now is None else now, rec, CFG)


def home(commute=None, now=None) -> dict:
    """Home at 7:30 in the morning with the sky beside the day, as the bot
    builds it, and the commute card where build places it."""
    import webui_stub_server as W
    src = F.sources("normal", dm=W.DM, main=W.MAIN)
    src.now = at(7, 30) if now is None else now
    src.commute = commute or {}
    src.cases = []  # no work cases: the case store is not read
    p = H.build(src)
    p["sky"] = tile(NOON, state("sky"))
    return p


def served(stub) -> None:
    for n in (1, 2, 3):
        stub.files[fid(n)] = (f"commute-{KINDS[n - 1]}-{DAY}.txt", "text/plain; charset=utf-8", BODY.encode())


def open_home(app, payload, width=390, scheme="light", init=CLIP):
    page, stub, errors = app(home=payload, viewport={"width": width, "height": 900},
                             context={**PHONE_CTX, "color_scheme": scheme}, init=init, setup=served)
    open_today(page)
    if (payload.get("commute") or {}).get("show"):  # one folded line under the list: open it
        page.locator(".h-commute-fold > summary").click()
    return page, stub, errors


def test_no_card_when_the_bot_says_it_does_not_show(app):
    from playwright.sync_api import expect
    for c in (None, {**card(), "show": False}):
        p = home()
        p["commute"] = c
        page, _stub, errors = open_home(app, p)
        expect(page.locator(".h-list")).to_be_visible()
        expect(page.locator(".h-commute, .h-commute-fold")).to_have_count(0)
        assert not errors, errors
    assert home(card(now=at(11, 0)))["commute"] is None  # after the window the bot sends none


def test_three_choices_sit_in_one_folded_line_under_the_list(app):
    from playwright.sync_api import expect
    page, stub, errors = open_home(app, home(card()))
    box = page.locator(".h-commute")
    expect(page.locator(".h-commute-fold > summary")).to_have_text("For your commute")
    expect(box.locator("h2")).to_have_count(0)  # its title is the fold's line
    expect(box).to_contain_text("About 15 minutes with Claude. Pick one. Tacitus does the work after.")
    expect(box.locator("li")).to_have_count(3)
    for i, text in enumerate(LINES):
        li = box.locator("li").nth(i)
        expect(li.locator("p").first).to_have_text(text)
        expect(li.get_by_role("button")).to_have_text("Copy for Claude")
    expect(box.get_by_role("button", name="Not today")).to_be_visible()
    top = lambda sel: page.locator(sel).first.bounding_box()["y"]  # noqa: E731
    # The list comes first (docs/webchat.md, Home): the card under it, never pushing it down.
    wait_for(lambda: top(".h-list .h-block") < top(".h-commute-fold"))
    assert stub.commute_posts == []  # drawing the card asks the bot for nothing
    assert not errors, errors


def _started(stub, n):
    """The bot's answer to a start: the card as it is once that choice went."""
    states = tuple("started" if i == n else "prepared" for i in (1, 2, 3))
    return lambda body: (stub.set_home(home(card(states=states))) if body["act"] == "start" else None,
                         {"ok": True, "said": f"On your commute: {LINES[n - 1]}"})[1]


def test_a_ready_text_is_copied_inside_the_tap_then_the_start_is_recorded(app):
    from playwright.sync_api import expect
    page, stub, errors = open_home(app, home(card()))
    stub.commute_answer = _started(stub, 2)
    btn = page.locator(".h-commute li").nth(1).get_by_role("button")
    expect(btn).to_have_text("Copy for Claude")
    page.wait_for_timeout(200)                               # the text came when the card drew
    btn.click()
    wait_for(lambda: page.evaluate("window.__copied"), equals=[{"tap": True, "text": BODY}])
    expect(page.locator("#toast")).to_have_text("Copied. Open Claude, paste it, then start voice.")
    wait_for(lambda: stub.commute_posts, equals=[{"act": "start", "batch": 2}])  # after the copy, never before
    box = page.locator(".h-commute")
    expect(box.locator("p")).to_have_text([f"On your commute: {LINES[1]}", "Open Claude, paste it, then start voice.",
                                           "When you arrive, copy Claude's work order and paste it into Ask Tacitus."])
    again = box.get_by_role("button", name="Copy again")
    expect(again).to_be_visible()
    again.click()                                            # pasted nothing? the same text, again
    wait_for(lambda: page.evaluate("window.__copied"), equals=[{"tap": True, "text": BODY}] * 2)
    wait_for(lambda: len(stub.commute_posts) == 2)           # the bot's second start changes nothing
    assert not errors, errors


def test_with_no_text_ready_the_tap_makes_it_and_copies_it_in_the_same_tap(app):
    from playwright.sync_api import expect
    page, stub, errors = open_home(app, home(card(files=(True, False, True))))
    made = card(files=(True, True, True))
    stub.commute_delay = 0.8

    def answer(body):
        if body["act"] == "prepare":
            return {"ok": True, "file": made["lines"][1]["file"]}
        stub.set_home(home(card(states=("prepared", "started", "prepared"))))
        return {"ok": True}
    stub.commute_answer = answer
    li = page.locator(".h-commute li").nth(1)
    expect(li.get_by_role("button")).to_have_text("Copy for Claude")
    li.get_by_role("button").click()
    expect(li.get_by_role("status")).to_have_text("Getting it ready. This takes a few seconds.")
    wait_for(lambda: page.evaluate("window.__copied"), equals=[{"tap": True, "text": BODY}])  # begun in the tap
    wait_for(lambda: stub.commute_posts, equals=[{"act": "prepare", "batch": 2}, {"act": "start", "batch": 2}])
    expect(page.locator("#toast")).to_have_text("Copied. Open Claude, paste it, then start voice.")
    assert not errors, errors


def test_a_copy_the_phone_refuses_shows_the_text_with_copy(app):
    from playwright.sync_api import expect
    page, stub, errors = open_home(app, home(card()), init=REFUSE)
    stub.commute_answer = _started(stub, 1)
    page.wait_for_timeout(200)
    page.locator(".h-commute li").nth(0).get_by_role("button").click()
    sheet = page.locator("#commute-sheet")
    expect(sheet).to_be_visible()
    expect(sheet.locator("p")).to_have_text("Your phone did not let Tacitus copy it. Tap Copy, or hold on the text "
                                            "and copy it.")
    wait_for(lambda: sheet.locator("textarea").input_value(), equals=BODY)
    wait_for(lambda: page.evaluate("() => { const t = document.querySelector('#commute-sheet textarea');"
                                   " return t.selectionEnd - t.selectionStart; }"), equals=len(BODY))
    wait_for(lambda: stub.commute_posts, equals=[])          # nothing copied yet: no start
    sheet.get_by_role("button", name="Copy").click()
    expect(sheet).to_be_hidden()
    wait_for(lambda: page.evaluate("window.__exec"), equals=1)
    wait_for(lambda: stub.commute_posts, equals=[{"act": "start", "batch": 1}])
    expect(page.locator("#toast")).to_have_text("Copied. Open Claude, paste it, then start voice.")
    # Close leaves it as it was
    page.evaluate("window.__exec = 0")
    page.locator(".h-commute").get_by_role("button", name="Copy again").click()
    expect(sheet).to_be_visible()
    sheet.get_by_role("button", name="Close").click()
    expect(sheet).to_be_hidden()
    page.wait_for_timeout(200)
    wait_for(lambda: (page.evaluate("window.__exec"), len(stub.commute_posts)), equals=(0, 1))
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
    wait_for(lambda: page.evaluate("window.__copied"), equals=[])
    assert not errors, errors


def test_once_copied_the_card_says_where_to_paste_and_where_the_work_order_goes(app):
    from playwright.sync_api import expect
    page, stub, errors = open_home(app, home(card(states=("started", "prepared", "prepared"), now=at(8, 0)),
                                             now=at(8, 0)))
    box = page.locator(".h-commute")
    expect(box.locator("p")).to_have_text([f"On your commute: {LINES[0]}", "Open Claude, paste it, then start voice.",
                                           "When you arrive, copy Claude's work order and paste it into Ask Tacitus."])
    expect(box.get_by_role("button")).to_have_text(["Copy again"])
    assert not errors, errors


def test_two_texts_are_copied_one_after_the_other(app):
    from playwright.sync_api import expect
    cid = f"commute-{DAY.isoformat()}-1"
    files = [{"id": fid(n), "name": f"commute-plan-{DAY}{tail}.txt", "mimetype": "text/plain; charset=utf-8",
              "size": len(BODY)} for n, tail in ((1, ""), (2, "-notes"))]

    def two(state):
        rec = {"days": {DAY.isoformat(): {"batches": [cid]}},
               "commutes": {cid: {"id": cid, "day": DAY.isoformat(), "kind": "plan", "line": LINES[0], "state": state,
                                  "items": [], "file": files[0], "file2": files[1]}}}
        return C.card(at(7, 30), rec, {**CFG, "texts": 2})
    page, stub, errors = open_home(app, home(two("prepared")))
    stub.files[fid(2)] = ("notes.txt", "text/plain; charset=utf-8", b"THE NOTES")
    stub.commute_answer = lambda body: (stub.set_home(home(two("started"))), {"ok": True, "said": ""})[1]
    box = page.locator(".h-commute")
    page.wait_for_timeout(200)
    box.get_by_role("button", name="Copy for Claude").click()
    wait_for(lambda: page.evaluate("window.__copied"), equals=[{"tap": True, "text": BODY}])
    expect(page.locator("#toast")).to_have_text("Copied. Paste it into Claude, then come back for the notes.")
    expect(box.get_by_role("button")).to_have_text(["Copy the notes", "Copy part 1 again"])
    expect(box.locator("p").nth(1)).to_have_text("Paste it into Claude. Then come back, copy the notes and paste "
                                                 "them too. Then start voice.")
    page.wait_for_timeout(200)                               # the notes came when the card drew
    box.get_by_role("button", name="Copy the notes").click()
    wait_for(lambda: page.evaluate("window.__copied"),
             equals=[{"tap": True, "text": BODY}, {"tap": True, "text": "THE NOTES"}])
    expect(page.locator("#toast")).to_have_text("Copied. Paste it into Claude too, then start voice.")
    assert not errors, errors


SIZES = """() => [...document.querySelectorAll('.h-commute button, #commute-sheet button')]
  .filter((b) => b.getClientRects().length && b.getBoundingClientRect().height < 44).map((b) => b.textContent)"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [382, 390, 669, 951])
def test_the_card_and_its_sheet_hold_at_every_width_in_both_themes(app, width, scheme):
    from playwright.sync_api import expect
    page, stub, errors = open_home(app, home(card(files=(True, False, True))), width=width, scheme=scheme,
                                   init=REFUSE)
    box = page.locator(".h-commute")
    expect(box.locator("li").nth(0).get_by_role("button")).to_have_text("Copy for Claude")
    wait_for(lambda: (b := box.bounding_box())["x"] >= 0 and b["x"] + b["width"] <= width)
    wait_for(lambda: page.evaluate(SIDEWAYS)[0], equals=0)
    wait_for(lambda: page.evaluate(SIZES), equals=[])
    page.wait_for_timeout(200)
    box.locator("li").nth(0).get_by_role("button").click()
    sheet = page.locator("#commute-sheet")
    expect(sheet).to_be_visible()
    wait_for(lambda: (b := sheet.bounding_box())["x"] >= 0 and b["x"] + b["width"] <= width)
    wait_for(lambda: page.evaluate(SIZES), equals=[])
    assert not errors, errors


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
