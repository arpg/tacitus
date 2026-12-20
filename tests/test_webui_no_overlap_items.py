"""Nothing collides around an item's thread (tests/webui_layout.py, RULES),
as tests/test_webui_no_overlap.py checks the other states: an item of each
kind a person meets with one list on, opened in its thread on the right (on
a phone, the whole screen), at every size of the grid by area (this file the
windows; the _short, _phones and _keyboard files the rest), its context in view
and its thread scrolled halfway, the list beside it scrolled halfway, and
with the keyboard up its box. Made-up data only.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import webui_layout as L  # noqa: E402
from webui_browser import app, browser, open_today, stub_factory  # noqa: E402,F401  (the fixtures)


# An item opened on Home, of each kind a person meets with one list on: a
# drafted reply that waits for Send (its card in the item), a meeting that
# waits for Create, a reply owed (its mail and its note box), a decision,
# a to-do, a close proposal and a letter.
ITEM_KINDS = {"send": "reply:response-r1", "meeting": "request:w42", "reply": "reply:response-r2",
              "decision": "reply:response-r2", "to-do": "item:deadline-w1", "looks done": "proposal:task-s2",
              "letter": "letter:lc-made-up-1"}
SEND_VALUE = {"conversation_id": "conv-r1", "draft_id": "d-made-up"}
ITEM_MAIL = {"conv-r1": [{"id": "m-1", "from": {"name": "Sam Rivera", "address": "sam.rivera@example.org"},
                          "sent": "2026-11-20T15:00:00Z", "subject": "Seminar date",
                          "text": "Could you give the seminar in March?\nAny Thursday works for us."}],
             "conv-r2": [{"id": "m-2", "from": {"name": "Alex Kim", "address": "alex.kim@example.org"},
                          "sent": "2026-11-18T15:00:00Z", "subject": "Data access form",
                          "text": "Please sign the form and send it back."}]}


def _item_sources(held, kind):
    """One list's afternoon for `kind`: the edge data's long project name on
    its requests, and for a drafted reply the Send card the stub holds (held)
    in response-r1's place."""
    import home_fixtures as F
    import webui_stub_server as W

    def src(tz=""):
        got = F.sources("normal", dm=W.DM, main=W.MAIN)
        got.one_list = True
        got.rows["task-s2"]["close_proposal"] = {"why": "The slides went out on Friday", "first_at": "2026-11-20T10:00:00Z"}
        if kind == "decision":
            got.replies[1]["queued"] = {"outcome": "decision", "note": "Do you sign it as the lab's lead?",
                                        "choices": ["Yes, I can sign it", "No, ask the lab manager"]}
        if held.get("card"):
            got.requests = {"waiting": [held["card"]] + got.requests["waiting"][1:], "done": []}
        for r in got.requests["waiting"]:
            r["project"] = L.LONG_PROJECT
        return got
    return src


def _with_items(held, kind):
    def setup(stub):
        from test_webui_case_briefing import a_case
        from webui_browser import _request, card_block
        stub.letters = [a_case()]
        stub.mails = ITEM_MAIL
        stub.deeper_stored, stub.deeper_delay = True, None
        if kind == "send":
            send = _request(stub, "Confirm send", fields=[{"label": "To", "value": "sam.rivera@example.org"},
                                                          {"label": "Subject", "value": "Re: Seminar date"}],
                            body="Hi Sam,\n\nThursday March 12 works.\n\nBest", actions=[
                                {"id": "approve_send", "label": ":outbox_tray: Send", "value": SEND_VALUE, "style": "primary"},
                                {"id": "edit_draft", "label": ":pencil2: Edit", "value": SEND_VALUE, "style": ""},
                                {"id": "cancel_send", "label": "Not needed", "value": SEND_VALUE, "style": "danger"}])
            held["card"] = card_block(stub, send).get("req")
        stub.home = stub.real_payload()
    return setup


@pytest.mark.parametrize("size", L.AREAS["windows"], ids=L.size_id)
def test_an_items_thread_of_each_kind_collides_with_nothing(app, size):
    check_items(app, size)


def check_items(app, size):
    """Each kind of item opened in its thread at this size (with the keyboard
    up, the box of a reply owed): no break of RULES with its context in view,
    its thread scrolled halfway, and the list beside it scrolled halfway."""
    from playwright.sync_api import expect
    w, _h, kb = size
    found = []
    for kind, ref in ([("reply", "reply:response-r2")] if kb else ITEM_KINDS.items()):
        held: dict = {}
        page, stub, errors = L.open_app(app, size, one_list=True, home_src=_item_sources(held, kind),
                                        setup=_with_items(held, kind))
        open_today(page)
        page.locator(f".h-block[data-ref='{ref}'] > a").click()
        pane = page.locator("#item")
        expect(pane.locator(f".i-ctx[data-item='{ref}']")).to_be_visible()
        expect(pane.locator("[data-part='brief'] .h-quiet")).to_have_count(0)
        if kind in ("send", "meeting"):
            expect(pane.locator("[data-part='req'] .card")).to_be_visible()  # its card, in its thread
        found += [f"[{kind}, opened] {v}" for v in L.violations(page)]
        page.evaluate("(b => { b.scrollTop = (b.scrollHeight - b.clientHeight) / 2; })($('item-body'))")
        found += [f"[{kind}, its thread halfway] {v}" for v in L.violations(page)]
        if page.evaluate("getComputedStyle($('threads')).display !== 'none'"):  # the list beside it
            page.evaluate("(b => { b.scrollTop = (b.scrollHeight - b.clientHeight) / 2; })($('thread-list'))")
            found += [f"[{kind}, the list halfway] {v}" for v in L.violations(page)]
        if kb:
            L.keyboard_up(page, size, "#item-text")
            found += [f"[{kind}, its box with the keyboard up] {v}" for v in L.violations(page)]
        found += [f"[{kind}] page error: {e}" for e in errors]
        page.context.close()
    assert not found, f"{len(found)} breaks at {L.size_id(size)}:\n  " + "\n  ".join(found)
