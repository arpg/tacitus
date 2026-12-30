"""A Home item that waits for a tap shows its card in place (docs/webchat.md,
Home items, "A card in its item"): a drafted reply's Send card, a meeting's
Create card, a card that lives in its conversation, each with the card's own
fields, body and buttons on the card's own route, whatever list of requests
the app holds; one line on what the button does, then the card; Working
while the press is on its way, the card's status line, and the item leaves
Home. An app that cannot draw the card opens it where it is. Around an open
item: the bar at Home's foot is a thin handle, Give a file scrolls away with
Home, a project's long name is never cut with a count or mid-word, and a
redraw keeps the field a person is using.

The bot's own code answers (tests/webui_stub_server.py, `home_src`,
`one_list`): Home and the items are home_screen's and home_items' on the
made-up sources of tests/home_fixtures.py; the card's block is the stub's
own Action requests. Made-up data only."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
import webui_layout as L  # noqa: E402
import webui_stub_server as W  # noqa: E402
from webui_browser import (  # noqa: E402,F401  (the fixtures)
    FAKE_VIEWPORT, SIDEWAYS, SMALL_TARGETS, _request, app, browser, card_block, open_item, open_today, settled, stub_factory, wait_for,
)

# The widths the brief names, each at a height a phone or a computer has.
SIZES = [(382, 678), (594, 820), (669, 380), (867, 587), (1187, 857)]
SIZE_IDS = [f"{w}x{h}" for w, h in SIZES]
LONG = "Seeing through drifting snow at the ridge station on a made-up survey that runs on"
MAIL = {"conv-r1": [{"id": "m-1", "from": {"name": "Sam Rivera", "address": "sam.rivera@example.org"},
                     "sent": "2026-11-20T15:00:00Z", "subject": "Seminar date",
                     "text": "Could you give the seminar in March?\nAny Thursday works for us."}]}
VALUE = {"conversation_id": "conv-r1", "draft_id": "d-made-up"}
SEND_ACTS = [{"id": "approve_send", "label": ":outbox_tray: Send", "value": VALUE, "style": "primary", "word": "send"},
             {"id": "edit_draft", "label": ":pencil2: Edit", "value": VALUE, "style": "", "word": "edit"},
             {"id": "cancel_send", "label": "Not needed", "value": VALUE, "style": "danger", "word": "cancel"}]
NEVER = ("[cut:", "more characters]", "could not check this", "Project:", "It came in today", "Open its card")


def sources(state: dict):
    """One list's afternoon, the requests a test sets in `state`."""
    def src(tz=""):
        got = F.sources("normal", dm=W.DM, main=W.MAIN)
        got.one_list = True
        if "requests" in state:
            got.requests = state["requests"]
        for lid in state.get("closed", ()):  # a send closed its row
            got.replies = [r for r in got.replies if r["id"] != lid]
            got.rows.pop(lid, None)
            got.open_ids.discard(lid)
        return got
    return src


def item_app(app, size, state, **kw):
    """The app on Home at `size` (touch below a computer's), one list on, the
    deeper briefing stored for none, the mail of conv-r1 readable."""
    from playwright.sync_api import expect
    w, h = size
    touch = w < 900 or kw.pop("touch", False)
    ctx = {"timezone_id": F.ZONE_NAME, **(L.TOUCH if touch else {}), **kw.pop("context", {})}

    def setup(stub):
        stub.mails = MAIL
        stub.deeper_stored, stub.deeper_delay = False, None
        stub.home = stub.real_payload()
    page, stub, errors = app(viewport={"width": w, "height": h}, context=ctx, home_src=sources(state),
                             one_list=True, setup=setup, init=FAKE_VIEWPORT if touch else None, **kw)
    page.wait_for_selector("html[data-placed]", state="attached")
    if touch:
        page.evaluate(f"__vv.width = {w}; __vv.height = {h}; dispatchEvent(new Event('resize'))")
    expect(page.locator("#live.on")).to_be_attached()
    open_today(page)
    expect(page.locator(".h-main .h-block").first).to_be_visible()
    settled(page)
    return page, stub, errors


def opened(page, ref):
    """The item's thread on the right (open_item): its pane."""
    return open_item(page, ref)


def drafted(page, stub, state, actions=SEND_ACTS):
    """The bot drafts the reply of response-r1: its Send card in the DM, and
    Home lists it in the reply's place (its block as Action requests gives
    it, which the item's read carries)."""
    send = _request(stub, "Confirm send", fields=[{"label": "To", "value": "sam.rivera@example.org"},
                                                  {"label": "Subject", "value": "Re: Seminar date"}],
                    body="Hi Sam,\n\nThursday March 12 works.\n\nBest", actions=actions)
    state["requests"] = {"waiting": [card_block(stub, send)["req"]], "done": []}
    stub.set_home(stub.real_payload())
    return send


def text_of(page) -> str:
    return page.evaluate("document.body.innerText")


def test_a_press_that_did_nothing_gives_the_card_and_its_row_back(app):
    """The delete of No reply needed failed: the card says why, its buttons
    stay, and its row on Home stops saying Working."""
    from playwright.sync_api import expect
    state: dict = {}
    page, stub, errors = item_app(app, (1187, 857), state)
    send = drafted(page, stub, state)
    card = opened(page, "reply:response-r1")
    stub.acted = lambda *a: None
    stub.change_was, stub.change = stub.change, lambda *a, **k: None    # the bot has not answered yet
    card.locator("button[data-action='approve_send']").click()
    row = page.locator(".h-block[data-ref='reply:response-r1']")
    expect(row.locator(".st-working")).to_have_count(1)
    page.wait_for_timeout(400)      # past the stub's own answer
    stub.change = stub.change_was
    said = "Nothing was done: the draft was not deleted (Gmail did not answer)."
    stub.change(send, "card", card=dict(send["card"], failed=said))
    expect(card.locator(".answer-failed")).to_have_text(said)
    expect(card.locator("button[data-action='approve_send']")).to_be_enabled()
    expect(row.locator(".st-working")).to_have_count(0)
    assert not errors, errors


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
def test_a_reply_that_waits_for_send_shows_its_card_in_the_item_whatever_list_the_app_holds(app, size):
    """The owner's report: a reply he opened turns into its Send card while
    his app's list of requests is stale (its read fails here). The item
    draws the card from its own read: To, Subject, the body and Send, Edit,
    Not needed on the card's own route; one line on what Send does; nothing
    to open elsewhere and no line that repeats the card. Send keeps Working
    until the bot's answer, the item shows the card's status line, and
    leaves Home once Home no longer lists it."""
    from playwright.sync_api import expect
    state: dict = {}
    page, stub, errors = item_app(app, size, state, context={"service_workers": "block"})
    page.route("**/api/requests*", lambda route: route.abort())  # the list's read fails from here on
    page.evaluate("S.reqs = null")
    ref = "reply:response-r1"
    block = opened(page, ref)
    send = drafted(page, stub, state)
    expect(page.locator(f".h-block[data-ref='{ref}'] .h-item .h-reason")).to_have_text("A card waits for your tap")
    asked = list(stub.deeper_posts)  # the reply's, asked for as it opened
    card = block.locator("[data-part='req'] .card")
    expect(card.locator(".card-fields dd")).to_have_text(["sam.rivera@example.org", "Re: Seminar date"])
    expect(card.locator(".card-body")).to_contain_text("Thursday March 12 works.")
    expect(card.locator(".card-actions button")).to_have_text([re.compile("Send$"), re.compile("Edit$"), "Not needed"])
    expect(block.locator("[data-part='choices'] .btn, a.btn")).to_have_count(0)  # nothing to open: the card is here
    expect(block.locator("[data-part='brief']")).to_have_text("Nothing goes out until you tap Send.")  # one line
    expect(block.locator("details.card-quoted summary").first).to_have_text("The email from Sam Rivera, Nov 20")
    wait_for(lambda: order(block), equals=["mail", "brief", "req"])  # the mail folded, one line, then the card
    wait_for(lambda: [w for w in NEVER if w in block.inner_text()], equals=[])
    if size[0] < 900:
        wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
        wait_for(lambda: page.evaluate(SIDEWAYS)[0], equals=0)
    found = L.violations(page)
    assert not found, found
    # Send: Working while on its way, then the card's answer, then the item leaves Home.
    settled(page)
    held = []
    page.route("**/actions", lambda route: held.append(route))
    card.locator("button[data-action='approve_send']").click()
    wait_for(lambda: held)
    expect(card.locator(".card-note")).to_have_text("Working...")
    expect(card.locator("button[data-action='approve_send']")).to_be_disabled()
    held[0].continue_()
    wait_for(lambda: [(c["id"], c["action_id"]) for c in stub.clicks], equals=[(send["id"], "approve_send")])
    expect(block.locator("[data-part='req'] [role='status']")).to_have_text(re.compile(r"Done: approve_send\.$"))  # its answer, in place
    state.update(requests={"waiting": [], "done": []}, closed=["response-r1"])
    stub.set_home(stub.real_payload())  # Home lists it no more: it holds its place a moment, then goes
    expect(page.locator(f".h-block[data-ref='{ref}']")).to_have_count(1)
    wait_for(lambda: page.locator(f".h-block[data-ref='{ref}']").count(), equals=0, timeout=12)
    wait_for(lambda: stub.deeper_posts, equals=asked)  # a card is the item: no deeper briefing beside it
    assert [e for e in errors if "ERR_FAILED" not in e] == [], errors


def order(block):
    return block.evaluate("(e) => [...e.querySelector('.h-body').children].filter((c) => c.childElementCount || "
                          "c.textContent.trim()).map((c) => c.dataset.part)")


@pytest.mark.parametrize("size", [SIZES[0], SIZES[-1]], ids=[SIZE_IDS[0], SIZE_IDS[-1]])
def test_a_meeting_waits_in_its_item_with_create_and_says_what_create_does(app, size):
    from playwright.sync_api import expect
    state: dict = {}
    page, stub, errors = item_app(app, size, state)
    ev = _request(stub, "Create this event?", kind="event", fields=[
        {"label": "Subject", "value": "Review panel"}, {"label": "When", "value": "Thu, 10:00 to 10:30 AM"},
        {"label": "Attendees", "value": "sam.rivera@example.org"}],
        body="", actions=[{"id": "approve_event", "label": ":calendar: Create", "value": {"e": 1}, "style": "primary",
                           "word": "create"}])
    stub.request_context[ev["id"]] = {"project": LONG[:40] + " [cut: 44 more characters]"}  # a value cut upstream
    state["requests"] = {"waiting": [card_block(stub, ev)["req"]], "done": []}
    stub.set_home(stub.real_payload())
    ref = f"request:{ev['id']}"
    expect(page.locator(f".h-block[data-ref='{ref}']")).to_be_visible()
    block = opened(page, ref)
    expect(block.locator("[data-part='brief']")).to_have_text("Your calendar does not change until you tap Create.")
    expect(block.locator("[data-part='req'] .card .card-actions button")).to_have_text([re.compile("Create$")])
    expect(block.locator(".req-proj")).to_have_text("Seeing through drifting snow at the\u2026")  # whole words, no count
    wait_for(lambda: [w for w in NEVER if w in text_of(page)], equals=[])
    block.locator("button[data-action='approve_event']").click()
    wait_for(lambda: [c["action_id"] for c in stub.clicks], equals=["approve_event"])
    expect(block.locator("[data-part='req'] [role='status']")).to_have_text(re.compile(r"Done: approve_event\.$"))
    assert not errors, errors


@pytest.mark.parametrize("size", [SIZES[0], SIZES[-1]], ids=[SIZE_IDS[0], SIZE_IDS[-1]])
def test_a_card_that_lives_in_its_conversation_is_shown_in_its_item_and_settles_on_its_row_too(app, size):
    """Where you answer: in the conversation. The Send card lives under the
    reply in its thread, and the item shows the same card with a link to the
    conversation; a press in the item answers it, and the thread's row in
    the conversation settles too."""
    from playwright.sync_api import expect
    state: dict = {}
    page, stub, errors = item_app(app, size, state, cards_in_thread=True)
    ask = stub.add(W.MAIN, "Draft the seminar reply.", author="owner")
    send = stub.add(W.MAIN, "", kind="card", thread_key=ask["thread_key"], event="card", card={
        "kind": "send", "title": ":lock: *Confirm send*", "fields": [{"label": "To", "value": "sam.rivera@example.org"}],
        "lines": [], "body": "Thursday works.", "quoted": "", "actions": SEND_ACTS, "select": None, "block_id": "",
        "footer": "", "fallback_text": "Send", "thread_ts": "", "ea_channel": W.MAIN, "content_fingerprint": "",
        "no_default": False})
    block_of = next(j for j in stub.requests()["waiting"] if j["id"] == send["id"])
    state["requests"] = {"waiting": [block_of], "done": []}
    stub.set_home(stub.real_payload())
    ref = "reply:response-r1"
    wait_for(lambda: page.evaluate(f"(S.home.left.find((x) => x.id === {ref!r}) || {{}}).kind"), equals="request")
    block = opened(page, ref)
    card = block.locator("[data-part='req'] .card")
    expect(card.locator(".card-actions button")).to_have_text([re.compile("Send$"), re.compile("Edit$"), "Not needed"])
    expect(block.locator("[data-part='req'] a.req-from")).to_have_text("Open the conversation")
    expect(block.locator("[data-part='choices'] .btn")).to_have_count(0)  # no "Open it in its conversation": it is here
    card.locator("button[data-action='approve_send']").click()
    wait_for(lambda: [c["action_id"] for c in stub.clicks], equals=["approve_send"])
    expect(block.locator("[data-part='req'] [role='status']")).to_have_text(re.compile(r"Done: approve_send\.$"))
    L.go(page, f"#/{W.MAIN}")
    L.talk(page)
    row = page.locator(f"#messages .trow[data-thread='{ask['thread_key']}']")
    expect(row).to_be_visible()
    expect(row.locator(".card")).to_have_count(0)  # the row's waiting card settled with it
    assert not errors, errors


@pytest.mark.parametrize("size", [SIZES[0], SIZES[-1]], ids=[SIZE_IDS[0], SIZE_IDS[-1]])
def test_open_the_card_goes_where_the_card_is_when_the_app_cannot_draw_it(app, size):
    """An item read with no card (a bot from before) offers Open the card;
    it opens the card's thread where it is (a phone slides the conversation
    up), never the item again. A link to the card while its item is open
    does the same."""
    from playwright.sync_api import expect
    state: dict = {}
    page, stub, errors = item_app(app, size, state, context={"service_workers": "block"})
    page.route("**/api/requests*", lambda route: route.abort())  # no list of requests holds it either
    send = drafted(page, stub, state)
    ref = "reply:response-r1"
    wait_for(lambda: page.evaluate(f"(S.home.left.find((x) => x.id === {ref!r}) || {{}}).kind"), equals="request")
    stub.items[ref] = {k: v for k, v in stub.real.item(ref).items() if k != "req"}
    settled(page)
    page.evaluate("S.reqs = null")
    block = opened(page, ref)
    link = block.get_by_role("link", name="Open the card")
    expect(link).to_have_attribute("href", f"#/{W.DM.replace(':', '%3A')}/{send['thread_key']}")
    link.click()
    expect(page.locator(f"#messages .msg[data-id='{send['id']}'] .card")).to_be_visible()
    wait_for(lambda: page.evaluate("talkShown()"))
    assert [e for e in errors if "ERR_FAILED" not in e] == [], errors


@pytest.mark.parametrize("size", [(382, 678), (594, 820), (669, 380)], ids=["382x678", "594x820", "669x380"])
def test_on_a_phone_an_items_thread_takes_the_screen_with_its_way_back(app, size):
    """A phone opens the item full screen and returns to the Today tray."""
    from playwright.sync_api import expect
    page, stub, errors = item_app(app, size, {})
    expect(page.locator("#composer")).to_be_visible()
    give = page.locator("#give")
    wait_for(lambda: page.evaluate("$('give').compareDocumentPosition(document.querySelector('.h-list')) & Node.DOCUMENT_POSITION_PRECEDING"))
    pane = opened(page, "item:deadline-w1")
    found = L.violations(page)
    assert not found, found
    expect(page.locator("#threads")).to_be_hidden()          # the whole screen: no list behind it
    expect(page.locator("#channels")).to_be_hidden()
    wait_for(lambda: page.locator("#item").bounding_box()["width"], equals=size[0])
    expect(page.locator("#item-back")).to_be_visible()
    page.click("#item-back")
    expect(pane).to_be_hidden()
    expect(page.locator(".h-block[data-ref='item:deadline-w1']")).to_be_visible()   # the list, as it was
    expect(page.locator("#today-tray")).to_be_visible()
    page.locator("#today-close").click()
    expect(page.locator("#composer")).to_be_visible()
    expect(give).to_be_attached()
    assert not errors, errors


@pytest.mark.parametrize("width", [382, 1187])
def test_a_long_project_name_is_never_cut_mid_word_or_with_a_count(app, width):
    """A project chip too long for its place shows its first words whole and
    an ellipsis (the whole name is its title); a name the bot cut upstream
    shows no count anywhere."""
    page, stub, errors = item_app(app, (width, 800 if width > 900 else 678), {},
                                  context={"bypass_csp": True})
    if width < 900:
        page.add_init_script(L.FONT % '"DejaVu Sans"')
    for i in range(6):
        stub.add_room(f"Project {i:02d}")
    stub.add_room(LONG)
    cut = stub.add_room(LONG[:30] + " [cut: 54 more characters]")
    stub.add(cut["id"], "A note on the ridge.", author="owner")  # recent: the bar shows it first
    wait_for(lambda: page.locator("#channel-list .chip.room").count() > 0)
    page.goto(page.url.split("#")[0])  # read again with the rooms in
    page.wait_for_selector("#channel-list .chip.room")
    settled(page)
    names = page.locator("#channel-list .chip.room .c-name").all_inner_texts()  # settled: the bar drawn from the read after the reload
    full = [f"Project {i:02d}" for i in range(6)] + [LONG, LONG[:30], "Example project"]
    for n in names:
        assert "[cut:" not in n and "more characters" not in n, n
        if n.endswith("…"):
            head = n[:-1]
            assert any(f.startswith(head) and (len(f) == len(head) or f[len(head)] == " ") for f in full), n  # whole words
        else:
            assert n in full, n
        wait_for(lambda: page.evaluate("(n) => { const e = [...document.querySelectorAll('#channel-list .c-name')]"
                                       ".find((x) => x.textContent === n); return e.scrollWidth <= e.clientWidth + 1; }", n),
                 msg=n)  # no ellipsis drawn over it: what shows is the whole text
    wait_for(lambda: "[cut:" not in text_of(page))
    assert not errors, errors


def test_a_redraw_keeps_the_field_a_person_is_using_in_an_items_card_and_on_a_threads_row(app):
    """Words typed in a card's line inside an open item, and the focus, stay
    through Home read again and through the item read again; a card's line
    on a thread's row keeps them through the row list drawn again."""
    from playwright.sync_api import expect
    state: dict = {}
    page, stub, errors = item_app(app, (1187, 857), state)
    asks = [{"id": "approve_send", "label": "Send", "value": VALUE, "style": "primary", "word": "send",
             "ask": "a note to add"}]
    drafted(page, stub, state, actions=asks)
    ref = "reply:response-r1"
    wait_for(lambda: page.evaluate(f"(S.home.left.find((x) => x.id === {ref!r}) || {{}}).kind"), equals="request")
    block = opened(page, ref)
    field = block.locator("[data-part='req'] .card textarea.card-ask")
    field.click()
    field.type("Bring the projector")
    stub.set_home(stub.real_payload())  # Home read again
    stub.emit_item(ref)                 # and the item read again
    page.evaluate("renderThreads()")
    settled(page)
    expect(field).to_have_value("Bring the projector")
    expect(field).to_be_focused()
    # A changed card (its message updated) is drawn anew: the field gets its words and the focus back.
    m = next(x for x in stub.messages if x["kind"] == "card" and x["channel"] == W.DM)
    stub.change(m, "update", card=dict(m["card"], lines=["The draft is up to date."]))
    expect(block.locator("[data-part='req'] .card")).to_contain_text("The draft is up to date.")
    expect(field).to_have_value("Bring the projector")
    expect(field).to_be_focused()
    assert not errors, errors


@pytest.mark.parametrize("size", [(414, 582), (1187, 857)], ids=["phone", "desktop"])
def test_words_typed_on_a_waiting_draft_change_it_and_the_new_card_stays_in_the_item(app, size):
    """The owner's report: his words were cut, the open item did not show the
    Send card, and with the card there he had no box to change the draft.
    The box stays under the card, takes all he writes, and the revised
    draft's new card takes the old one's place in the open item."""
    from playwright.sync_api import expect
    state: dict = {}
    page, stub, errors = item_app(app, size, state)
    ref = "reply:response-r1"
    block, box = opened(page, ref), page.locator("#item-text")
    expect(box).to_be_visible()
    old = drafted(page, stub, state)
    expect(block.locator("[data-part='req'] .card-body")).to_contain_text("Thursday March 12 works.")  # no refresh
    expect(box).to_be_visible()
    expect(box).to_have_attribute("placeholder", "Tell Tacitus what to change in this draft")
    words = "Say that she led two projects.\n\n" + "She is careful and kind. " * 60
    box.fill(words)
    wait_for(lambda: box.evaluate("(t) => t.getBoundingClientRect().bottom <= innerHeight"))
    page.locator("#item-send").click()
    wait_for(lambda: [n[1] for n in stub.note_presses], equals=[words.strip()])
    wait_for(lambda: stub.note_presses[0][0]["draft"]["id"], equals=VALUE["draft_id"])
    new = _request(stub, "Confirm send", fields=[{"label": "To", "value": "sam.rivera@example.org"}],
                   body="Hi Sam,\n\nShe led two projects.\n\nBest", actions=SEND_ACTS)
    state["requests"] = {"waiting": [card_block(stub, new)["req"]], "done": []}
    stub.change(old, "status", kind="status", text="The new Send card is below.")
    stub.set_home(stub.real_payload())
    expect(page.locator("#item .card-body").last).to_contain_text("She led two projects.")
    expect(page.locator("#item-meta .st-done")).to_have_count(0)  # it never says it is done
    assert not errors, errors
