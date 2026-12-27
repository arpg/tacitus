"""The owner opens one kept mail thread (thread_keep.py, the button on its
Home item): that thread alone, by his own click, with the keep list and the
rules that keep a person above it. Made-up people and domains only; nothing
reaches the network or the real private dir."""
import json
from types import SimpleNamespace

import pytest

from test_home_items import FakeFE, ids
from test_keep_levels import COLLEAGUE, ME, _extract, _rules, _write_cfg, env  # noqa: F401
from test_keep_whole_text import CHAT, Mailbox, WHOLE, _mail, lane, mode  # noqa: F401
import home_fixtures as F

import home_items as I
import home_screen as H
import keep_gate
import ledger
import mail_privacy as mp
import model_routing as mr
import privacy_rules as pr
import remote_llm as rl
import thread_keep as tk

KIM = "kim@other.example.org"


@pytest.fixture
def two(env, monkeypatch):  # noqa: F811
    """Thread c1: two kept messages of two people, each with an applicant's
    words quoted. Thread c2 beside it: the same people, kept too."""
    monkeypatch.setattr(mr, "set_up", lambda home=None: ["claude"])
    monkeypatch.setattr(ledger, "get_open_entries", lambda: [])
    for mid, conv, frm in (("m1", "c1", COLLEAGUE), ("m2", "c1", KIM), ("m3", "c2", COLLEAGUE), ("m4", "c2", KIM)):
        _extract(_mail(mid, conv=conv, frm=frm), WHOLE)
    assert _levels() == {"m1": "local", "m2": "local", "m3": "local", "m4": "local"}
    return env


def _levels():
    index = mp.load_index()
    return {m: mp.level_of(r) for m, r in sorted(index["by_id"].items())}


def _store(d):
    return json.loads((d / pr.STORE_FILE).read_text())


# ── the act ───────────────────────────────────────────────────────────

def test_one_click_opens_the_whole_thread_and_that_thread_alone(two):
    assert tk.state("c1") == {"open": False, "can": True, "why": "", "names": "Claude", "files": True}
    out = tk.show("c1", True)
    assert out == {"ok": True, "said": "Done. Claude can read this thread now."}
    assert _levels() == {"m1": "full", "m2": "full", "m3": "local", "m4": "local"}
    assert [r["conversation_id"] for r in _store(two)[pr.OPENED]] == ["c1"]
    # a second click changes nothing, and a new message is open too
    before = (two / pr.STORE_FILE).read_bytes()
    assert tk.show("c1", True)["ok"] and (two / pr.STORE_FILE).read_bytes() == before
    _extract(_mail("m5", conv="c1", frm="lee@third.example.org"), WHOLE)
    assert _levels()["m5"] == "full"


def test_keep_it_private_again_puts_the_thread_back(two):
    tk.show("c1", True)
    assert tk.state("c1")["open"] is True
    out = tk.show("c1", False)
    assert out["ok"] and out["said"].startswith("Done. This thread is private again.")
    assert _levels()["m1"] == _levels()["m2"] == "local" and _store(two)[pr.OPENED] == []
    assert tk.show("c1", False)["ok"] and tk.state("c1")["can"] is True


def test_a_long_running_process_follows_both_clicks_at_once(two):
    """The mediator holds its context for a while; a written store is read
    again on the next decision."""
    held = pr.context()
    assert pr.context() is held
    data = _store(two) if (two / pr.STORE_FILE).exists() else {"rules": []}
    data[pr.OPENED] = [{"conversation_id": "c1", "at": "2026-11-03T18:00:00+00:00"}]
    import owner_trust
    owner_trust.write_owner_file(two / pr.STORE_FILE, json.dumps(data).encode(), mode=0o600)  # another process
    assert _levels()["m1"] == "full"


def test_a_chat_reads_the_opened_thread_and_no_other(mode, lane, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mr, "set_up", lambda home=None: ["codex"])
    monkeypatch.setattr(ledger, "get_open_entries", lambda: [])
    lane.use(_mail("m1"), _mail("m2", frm=KIM), _mail("m3", conv="c2"))
    kept = json.dumps([lane.read("get-conversation", c) for c in ("c1", "c2")])
    assert "slides for Monday" not in kept and "SECRET-LINE" not in kept
    assert tk.show("c1", True)["said"] == "Done. Codex can read this thread now."
    got = lane.read("get-conversation", "c1")
    assert not [m for m in got["messages"] if m.get("kept_level")] and pr.plain("local") not in json.dumps(got)
    if mode == "enforce":
        assert json.dumps(got).count("slides for Monday") == 2
        assert "SECRET-LINE" in json.dumps(lane.read("get-message", "m2"))
    assert "slides for Monday" not in json.dumps(lane.read("get-conversation", "c2"))


# ── what stays kept ───────────────────────────────────────────────────

def test_the_keep_list_wins(two):
    _write_cfg(two, keep_from_frontier={"domains": ["other.example.org"], "addresses": [], "admissions": True})
    assert tk.state("c1")["can"] is False and tk.state("c1")["why"] == tk.WHY["list"]
    assert tk.show("c1", True) == {"ok": False, "said": tk.WHY["list"]}
    assert _levels()["m1"] == "local" and pr.OPENED not in (_store(two) if (two / pr.STORE_FILE).exists() else {})
    pr.open_thread("c1")          # opened before the person came on the list
    assert _levels()["m2"] == "local"


def test_a_rule_that_keeps_a_person_wins(two):
    _rules({"text": "Mail from Kim stays private.", "match": f"person:{KIM}", "level": "local"})
    assert tk.state("c1")["why"] == tk.WHY["rule"] and not tk.show("c1", True)["ok"]
    pr.open_thread("c1")
    assert _levels()["m2"] == "local"


def test_a_person_of_the_row_on_the_keep_list_counts(two):
    row = {"id": "r1", "conversation_id": "c1", "from_email": "someone@army.mil"}
    assert tk.state("c1", row)["why"] == tk.WHY["list"] and not tk.show("c1", True, row)["ok"]
    held = {"id": "r1", "conversation_id": "c1", "kept_from_frontier": "listed domain mil"}
    assert tk.state("c1", held)["can"] is False


def test_files_of_an_applicant_stay_private_in_an_opened_thread(two):
    pr.open_thread("c1")
    dec = mp.decision_of(mp.load_index()["by_id"]["m1"])
    assert dec["level"] == "full" and dec["files_kept"] is True


# ── who can do it ─────────────────────────────────────────────────────

def test_an_unknown_thread_and_an_ordinary_one_are_refused(two):
    _extract(_mail("m9", conv="c9", body="Noon works."), "Noon works.")
    for conv in ("c-none", "", "c9", None):
        assert tk.show(conv, True) == {"ok": False, "said": tk.UNKNOWN}, conv
    assert _levels()["m1"] == "local"


def test_only_the_owners_process_opens_a_thread(two, monkeypatch):
    monkeypatch.setattr(rl, "_owner", lambda: False)
    pr.reset()
    assert tk.state("c1") == {} and tk.show("c1", True)["ok"] is False
    with pytest.raises(PermissionError):
        pr.open_thread("c1")


def test_the_copy_for_display_opens_nothing(two, monkeypatch):
    """The copy is in the assistant's own space: what it says of an opened
    thread counts nowhere, and the owner's list is not in it."""
    pr.open_thread("c1")
    assert pr.OPENED not in json.loads(pr.view_path().read_text())
    monkeypatch.setattr(rl, "_owner", lambda: False)
    monkeypatch.setattr(pr, "_view_data", lambda: {"rules": [], pr.OPENED: [{"conversation_id": "c1"}]})
    assert pr.build_context(rl.config())["opened"] == set()


def test_with_no_hosted_model_or_no_mail_gate_there_is_nothing_to_offer(two, monkeypatch):
    monkeypatch.setattr(mr, "set_up", lambda home=None: [])
    assert tk.state("c1") == {} and not tk.show("c1", True)["ok"]
    monkeypatch.setattr(mr, "set_up", lambda home=None: ["claude", "codex"])
    assert tk.state("c1")["names"] == "Claude and Codex"
    monkeypatch.setattr(mr, "set_up", lambda home=None: (_ for _ in ()).throw(mr.SetUpUnread("x")))
    assert tk.state("c1") == {}
    monkeypatch.setattr(mr, "set_up", lambda home=None: ["claude"])
    _write_cfg(two, mail="shadow")
    assert tk.state("c1") == {}


# ── the item follows ──────────────────────────────────────────────────

def test_the_threads_open_row_reads_the_new_level_at_once(two, monkeypatch):
    rows = [{"id": "r1", "conversation_id": "c1", "thread_brief": mp.thread_brief("c1")},
            {"id": "r2", "conversation_id": "c2", "thread_brief": mp.thread_brief("c2")}]
    monkeypatch.setattr(ledger, "get_open_entries", lambda: rows)
    monkeypatch.setattr(ledger, "set_metadata", lambda rid, **kw: next(r for r in rows if r["id"] == rid).update(kw))
    monkeypatch.setattr(mp, "_default_graph", lambda: pytest.fail("no mail is read"))
    assert [keep_gate.levels([r], key=lambda i: i["id"])[r["id"]] for r in rows] == ["local", "local"]
    assert tk.show("c1", True, rows[0]) == {"ok": True, "said": "Done. Claude can read this thread now."}
    assert [keep_gate.levels([r], key=lambda i: i["id"])[r["id"]] for r in rows] == ["full", "local"]
    tk.show("c1", False, rows[0])
    assert keep_gate.levels([rows[0]], key=lambda i: i["id"])["r1"] == "local"


def test_a_row_that_cannot_be_written_now_loses_nothing(two, monkeypatch):
    monkeypatch.setattr(ledger, "get_open_entries", lambda: (_ for _ in ()).throw(OSError("busy")))
    out = tk.show("c1", True)
    assert out == {"ok": True, "said": "Done. Claude can read this thread now." + tk.LATER}
    assert _levels()["m1"] == "full"


def test_a_store_that_cannot_be_written_says_so(two, monkeypatch):
    monkeypatch.setattr(pr, "_write_store", lambda data: (_ for _ in ()).throw(OSError("disk")))
    assert tk.show("c1", True) == {"ok": False, "said": tk.FAILED}
    assert _levels()["m1"] == "local"


# ── the button on the item ────────────────────────────────────────────

REF = "reply:response-r2"


@pytest.fixture
def card(two):
    """Home with one reply owed on thread c1, at the level of its mail."""
    def sources(tz=None):
        src = F.sources()
        level = mp.conversation_level("c1", mp.load_index())
        for x in (src.replies[1], src.rows["response-r2"]):
            x.update(keep_level=level, conversation_id="c1")
        return src
    h = H.Home(FakeFE(), clock=lambda: F.at(13, 10), sources=sources, background=False)
    h.hooks.keep, h.hooks.show = tk.state, tk.show
    return SimpleNamespace(h=h, env=two)


def test_the_item_of_a_kept_thread_has_the_button_and_says_what_it_does(card):
    it = card.h.item(REF)
    assert it["kept"] == "local" and ids(it) == ["outlook", "done", "later", "show"]
    show = it["choices"][-1]
    assert show["label"] == "Show this thread to Tacitus"
    assert show["confirm"] == ("Claude can then read this thread like your other mail, new messages in it too. "
                               "Your other private threads stay private. Files from applicants stay private too. "
                               "You can undo this here.")
    out, after = card.h.act(REF, "show", "", it["version"])
    assert after is None and out["ok"] and out["said"] == "Done. Claude can read this thread now."
    assert out["item"]["kept"] == "" and ids(out["item"])[-1] == "unshow" and "show" not in ids(out["item"])
    out, _after = card.h.act(REF, "unshow", "", out["item"]["version"])
    assert out["ok"] and out["item"]["kept"] == "local" and ids(out["item"])[-1] == "show"


def test_a_choice_the_item_does_not_offer_writes_nothing(card):
    for ref, choice, arg in ((REF, "unshow", ""), (REF, "show:c2", ""), ("reply:c1", "show", ""),
                             ("reply:response-r1", "show", "c2"), ("item:nope", "show", "c1")):
        assert card.h.act(ref, choice, arg)[0]["ok"] is False, (ref, choice)
    assert set(_levels().values()) == {"local"}
    # what the app sends beside the choice names no other thread
    assert card.h.act(REF, "show", "c2")[0]["ok"]
    assert _levels() == {"m1": "full", "m2": "full", "m3": "local", "m4": "local"}


def test_a_step_a_model_worded_never_opens_the_thread(card, monkeypatch):
    monkeypatch.setattr(I, "deeper_state", lambda *a: {"state": "ready", "steps": [{"id": "s1", "label": "Later"}]})
    monkeypatch.setattr(I, "deeper_step", lambda *a: {"choice": "show"})
    out, _after = card.h.act(REF, "step:s1")
    assert out["ok"] is False and out["said"] == I.NO_CHOICE and _levels()["m1"] == "local"


def test_a_second_click_on_a_button_that_is_gone_changes_nothing(card):
    seen = card.h.item(REF)["version"]
    assert card.h.act(REF, "show", "", seen)[0]["ok"]
    out, _after = card.h.act(REF, "show", "", seen)
    assert out["ok"] is False and out["said"] in (I.CHANGED, I.NO_CHOICE) and _levels()["m1"] == "full"


def test_a_thread_a_rule_keeps_says_which_kind_and_has_no_button(card):
    _write_cfg(card.env, keep_from_frontier={"domains": ["other.example.org"], "addresses": [], "admissions": True})
    it = card.h.item(REF)
    assert ids(it) == ["outlook", "done", "later"] and it["brief"]["next"] == tk.WHY["list"]
    assert "other.example.org" not in json.dumps(it) and KIM not in json.dumps(it)
    assert card.h.act(REF, "show")[0]["ok"] is False and _levels()["m1"] == "local"


def test_without_the_bots_hooks_the_item_offers_nothing(card):
    card.h.hooks.keep = lambda conv, row: (_ for _ in ()).throw(OSError("x"))
    assert "show" not in ids(card.h.item(REF))
    card.h.hooks.keep, card.h.hooks.show = tk.state, None
    assert card.h.act(REF, "show")[0]["ok"] is False and _levels()["m1"] == "local"
