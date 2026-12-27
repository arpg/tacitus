"""The threads the owner opened, in the web app's Settings, Models
(opened_threads.py, /api/settings/opened).

Pinned here:
  1. Each thread the owner opened has a row, one whose items are all closed
     and one whose mail is gone too, with the subject and the person Home
     shows, the time he opened it and no text of the mail.
  2. Keep it private again puts back that thread alone, through the hook of
     Home's own button, and Home is drawn again.
  3. The page cannot open a thread, and a request that may not press a
     card's buttons gets neither the list nor the button.
  4. The read asks no mail service and no model.
Made-up people and domains only.
"""
import json
from types import SimpleNamespace

import pytest

from test_keep_levels import COLLEAGUE, _write_cfg, env  # noqa: F401
from test_keep_whole_text import WHOLE
from test_thread_keep import KIM, LEE, REF, _levels, _store, card, two  # noqa: F401
from test_web_frontend import call, make, owner

import home_items as I
import home_screen as H
import ledger
import mail_privacy as mp
import opened_threads as page_mod
import privacy_rules as pr
import thread_keep as tk

PATH = "/api/settings/opened"


@pytest.fixture
def page(two):  # noqa: F811
    """The page on a bot whose Home has the hook of its button."""
    told = []
    home = SimpleNamespace(hooks=SimpleNamespace(show=tk.show), changed=lambda *a: told.append(1))
    p = page_mod.WebSettings(SimpleNamespace(home=home))
    p.told = told
    return p


def _rows(monkeypatch, *rows):
    """The ledger holds these rows."""
    monkeypatch.setattr(ledger, "records", lambda ids, convs, **kw: {
        "by_conv": {c: [r for r in rows if r["conversation_id"] == c] for c in convs}})


def _named(got):
    return [(t["title"], t["who"]) for t in got["threads"]]


# ── the list ──────────────────────────────────────────────────────────

def test_a_thread_whose_items_are_all_closed_has_a_row(page, monkeypatch):
    assert page.get() == {"threads": [], "label": "Keep it private again"}
    tk.show("c1", True)
    _rows(monkeypatch, {"id": "r1", "conversation_id": "c1", "status": "completed", "from_name": "Kim Example",
                        "from_email": KIM, "description": "Words a model wrote about it",
                        "metadata": json.dumps({"thread_brief": mp.thread_brief("c1")})})
    got = page.get()
    row = got["threads"][0]
    subject = mp.load_index()["by_conv"]["c1"][0]["subject"]
    assert subject and (row["id"], row["title"], row["who"]) == ("c1", subject, "Kim Example")
    assert row["at"] == H._ts(_store(pr.store_path().parent)[pr.OPENED][0]["at"])
    assert set(row) == {"id", "title", "who", "at"}
    assert got["label"] == I.UNSHOW["label"]


def test_the_row_names_the_thread_as_home_does(card):  # noqa: F811
    card.h.act(REF, "show", "", card.h.item(REF)["version"])
    shown = I.found(card.h.sources(), {"kind": "reply", "_lid": "response-r2", "_conv": "c1"})
    p = page_mod.WebSettings(SimpleNamespace(home=card.h))
    with pytest.MonkeyPatch.context() as mpatch:
        _rows(mpatch, {**shown.row, "from_name": I._who(shown)})
        assert _named(p.get())[0][1] == I._who(shown)


def test_with_no_item_left_the_person_is_the_one_who_wrote_last(page):
    tk.show("c1", True)
    assert _named(page.get())[0][1] == KIM


def _row(rid="r1", **kw):
    return {"id": rid, "conversation_id": "c1", "status": "open", "from_name": "Kim Example", "from_email": KIM, **kw}


def test_an_older_closed_item_does_not_hide_the_name(page, monkeypatch):
    """Its brief still states the level from before the thread was opened."""
    before = json.dumps({"thread_brief": mp.thread_brief("c1"), "kept_from_frontier": "applicant"})
    tk.show("c1", True)
    now = json.dumps({"thread_brief": mp.thread_brief("c1")})
    closed = _row(status="completed", from_name="Pat Doe", from_email=COLLEAGUE, metadata=before)
    _rows(monkeypatch, closed, _row("r2", metadata=now))
    assert _named(page.get()) == [("Monday", "Kim Example")]
    _rows(monkeypatch, closed)                        # the only one, and it names the thread
    assert _named(page.get()) == [("Monday", "Pat Doe")]
    _rows(monkeypatch, _row(metadata=before))         # Home still reads this one as kept
    assert _named(page.get()) == [("A kept message", "")]


@pytest.mark.parametrize("person", [{"from_email": LEE}, {"metadata": json.dumps({"earlier_senders": [LEE]})}])
def test_a_closed_item_of_a_person_on_the_keep_list_hides_the_name(page, two, monkeypatch, person):  # noqa: F811
    tk.show("c1", True)
    _write_cfg(two, keep_from_frontier={"domains": [], "addresses": [LEE]})
    _rows(monkeypatch, _row(status="completed", **person), _row("r2"))
    assert _named(page.get()) == [("A kept message", "")]


def test_with_no_records_left_the_items_own_level_counts(page, monkeypatch):
    before = json.dumps({"thread_brief": mp.thread_brief("c1")})
    tk.show("c1", True)
    now = json.dumps({"thread_brief": mp.thread_brief("c1")})
    mp.purge()
    _rows(monkeypatch, _row(status="completed", metadata=before))
    assert _named(page.get()) == [("A kept message", "")]
    _rows(monkeypatch, _row(status="completed", metadata=now))
    assert _named(page.get()) == [("Monday", "Kim Example")]


def test_a_person_the_mail_only_names_is_not_shown(page, monkeypatch):
    tk.show("c1", True)
    index = mp.load_index()
    for r in index["by_conv"]["c1"]:
        r["result"] = {**r["result"], "people": [{"name": "Morgan", "role": "applicant"}]}
    assert mp.thread_brief("c1")["people"]
    _rows(monkeypatch, _row(from_name="", from_email=COLLEAGUE))
    assert _named(page.get()) == [("Monday", COLLEAGUE)]
    _rows(monkeypatch)
    assert _named(page.get()) == [("Monday", KIM)]
    for r in index["by_conv"]["c1"]:
        r["own"] = True                               # the owner's own mail alone
    assert _named(page.get()) == [("Monday", "")]


def test_the_list_holds_no_text_of_the_mail(page, monkeypatch):
    tk.show("c1", True)
    brief = mp.thread_brief("c1")
    for m in brief["messages"]:
        m.update(gist="GIST-7Q", ask="ASK-7Q", quotes=["QUOTE-7Q"])
    _rows(monkeypatch, {"id": "r1", "conversation_id": "c1", "status": "open", "description": "DESCRIPTION-7Q",
                        "notes": "NOTES-7Q", "from_name": "Kim Example",
                        "metadata": json.dumps({"thread_brief": brief})})
    text = json.dumps(page.get())
    assert "7Q" not in text and not [ln for ln in WHOLE.splitlines() if len(ln) > 20 and ln in text]


def test_the_newest_one_is_first(page):
    data = {"rules": [], pr.OPENED: [{"conversation_id": "c1", "at": "2026-11-03T18:00:00+00:00"},
                                     {"conversation_id": "c2", "at": "2026-11-05T18:00:00+00:00"},
                                     "not a row", {"at": "2026-11-06T18:00:00+00:00"}]}
    import owner_trust
    owner_trust.write_owner_file(pr.store_path(), json.dumps(data).encode(), mode=0o600)
    pr.reset()
    assert [t["id"] for t in page.get()["threads"]] == ["c2", "c1"]


def test_a_thread_whose_mail_is_gone_has_a_row_and_can_be_taken_back(page):
    tk.show("c1", True)
    mp.purge()
    assert _named(page.get()) == [("A mail conversation", "")]
    got = page.save({"unshow": "c1"})
    assert got["threads"] == [] and got["said"] == "Done. Your privacy rules apply to this thread again."
    assert _store(pr.store_path().parent)[pr.OPENED] == []


def test_a_thread_a_later_rule_keeps_shows_no_name(page, two):  # noqa: F811
    tk.show("c1", True)
    _write_cfg(two, keep_from_frontier={"domains": [], "addresses": [KIM]})
    assert _named(page.get()) == [("A kept message", "")]


@pytest.mark.parametrize("broken", ["records", "ledger"])
def test_a_read_that_fails_leaves_the_row_and_its_button(page, monkeypatch, broken):
    tk.show("c1", True)

    def fail(*a, **kw):
        raise OSError("busy")
    monkeypatch.setattr(*((mp, "load_index") if broken == "records" else (ledger, "records")), fail)
    assert [t["id"] for t in page.get()["threads"]] == ["c1"]
    if broken == "records":
        assert _named(page.get()) == [("A kept message", "")]


def test_the_read_asks_no_mail_service_and_no_model(page, monkeypatch):
    import socket
    import subprocess
    tk.show("c1", True)

    def refuse(*a, **kw):
        raise AssertionError("the list went outside its records")
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    assert len(page.get()["threads"]) == 1


# ── the button ────────────────────────────────────────────────────────

def test_keep_it_private_again_puts_back_that_thread_alone(page):
    tk.show("c1", True)
    tk.show("c2", True)
    got = page.save({"unshow": "c1"})
    assert got["said"].startswith("Done. This thread is private again.")
    assert [t["id"] for t in got["threads"]] == ["c2"] and page.told == [1]
    assert _levels() == {"m1": "local", "m2": "local", "m3": "full", "m4": "full"}
    # a second tap, from a page that was read before: nothing changes
    assert page.save({"unshow": "c1"})["said"] == page_mod.GONE
    assert _levels()["m3"] == "full"


@pytest.mark.parametrize("body", [{"show": "c2"}, {"unshow": "c1", "on": True}, {"unshow": ""}, {"unshow": ["c1"]},
                                  {"unshow": None}, {}, [], "c2"])
def test_the_page_cannot_open_a_thread(page, body):
    tk.show("c1", True)
    before = pr.store_path().read_bytes()
    with pytest.raises(ValueError):
        page.save(body)
    assert pr.store_path().read_bytes() == before


def test_only_the_hook_of_homes_button_writes(page):
    tk.show("c1", True)
    calls = []
    page.fe.home.hooks.show = lambda *a: calls.append(a) or {"ok": False, "said": tk.FAILED}
    with pytest.raises(ValueError, match="Nothing was changed"):
        page.save({"unshow": "c1"})
    assert calls == [("c1", False, None)] and page.told == []
    page.fe.home.hooks.show = None     # a bot that does not wire Home's button
    assert page.get()["threads"] == []
    with pytest.raises(ValueError):
        page.save({"unshow": "c1"})


def test_only_the_owners_process_reads_the_list(page, monkeypatch):
    tk.show("c1", True)
    monkeypatch.setattr(pr, "owner", lambda: False)
    for run in (page.get, lambda: page.save({"unshow": "c1"})):
        with pytest.raises(ValueError, match="could not be read"):
            run()


def test_a_store_that_cannot_be_read_says_so(page, two):  # noqa: F811
    (two / pr.STORE_FILE).write_text("{")
    (two / pr.STORE_FILE).chmod(0o600)
    pr.reset()
    with pytest.raises(ValueError, match="Try again in a minute"):
        page.get()


def test_the_route_follows_the_rule_of_homes_button(page, tmp_path):
    """The owner's own web chat and a phone that may press a card's buttons
    read the list and take a thread back; any other gets neither."""
    tk.show("c1", True)
    fe = make(tmp_path)
    fe.home = page.fe.home
    fe.home_changed = lambda *a: None
    H.HomeSettings(fe)
    assert isinstance(fe.settings_pages["opened"], page_mod.WebSettings)
    fe.start()
    try:
        deny = {"X-Tacitus-Relay": "0123456789abcdef", "X-Tacitus-Relay-Cards": "deny"}
        allow = {**deny, "X-Tacitus-Relay-Cards": "allow"}
        body = {"unshow": "c1"}
        assert call(fe, "GET", PATH)[0] == 401 and call(fe, "POST", PATH, body)[0] == 401
        for headers in (deny, {"X-Tacitus-Relay": "0123456789abcdef"}):
            assert owner(fe, "GET", PATH, headers=headers)[0] == 403
            assert owner(fe, "POST", PATH, body, headers)[0] == 403
        assert owner(fe, "POST", PATH, body, {"Origin": "https://evil.example.test"})[0] == 403
        assert _levels()["m1"] == "full"
        status, _h, raw = owner(fe, "GET", PATH, headers=allow)
        assert status == 200 and [t["id"] for t in json.loads(raw)["threads"]] == ["c1"]
        status, _h, raw = owner(fe, "POST", PATH, body, allow)
        assert status == 200 and json.loads(raw)["threads"] == [] and _levels()["m1"] == "local"
    finally:
        fe.stop()
