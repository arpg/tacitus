"""The owner opens one kept mail thread (thread_keep.py, the button on its
Home item): that thread alone, by his own click, with the keep list and the
rules that keep a person above it. Made-up people and domains only; nothing
reaches the network or the real private dir."""
import json
from types import SimpleNamespace

import pytest

from test_home_items import FakeFE, ids
from test_keep_levels import COLLEAGUE, ME, _extract, _rules, _write_cfg, env  # noqa: F401
from test_keep_whole_text import CHAT, NEW, Mailbox, WHOLE, lane, mode  # noqa: F401
import bot_source
import home_fixtures as F
import test_keep_whole_text as W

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
LEE = "lee@third.example.org"
# Kim's answer below, with the words of an applicant who is at Lee's address.
QUOTES_LEE = WHOLE.replace("morgan.applicant@mail.example.net", LEE)


def _mail(mid="m1", **kw):
    """A message with its own time of arrival, so each is its own record."""
    return W._mail(mid, received=f"2026-11-02T1{mid[1:]}:00:00Z", **kw)


@pytest.fixture
def two(env, monkeypatch):  # noqa: F811
    """Thread c1: two kept messages of two people, each with an applicant's
    words quoted. Thread c2 beside it: the same people, kept too."""
    monkeypatch.setattr(mr, "set_up", lambda home=None: ["claude"])
    monkeypatch.setattr(ledger, "get_open_entries", lambda: [])
    monkeypatch.setattr(ledger, "records", lambda ids, convs, **kw: {"by_conv": {}})
    for mid, conv, frm in (("m1", "c1", COLLEAGUE), ("m2", "c1", KIM), ("m3", "c2", COLLEAGUE), ("m4", "c2", KIM)):
        _extract(_mail(mid, conv=conv, frm=frm), WHOLE)
    assert _levels() == {"m1": "local", "m2": "local", "m3": "local", "m4": "local"}
    return env


def _levels():
    index = mp.load_index()
    return {m: mp.level_of(r) for m, r in sorted(index["by_id"].items())}


def _answered(conv="c1"):
    """The owner wrote in the thread: applicant mail there is at Summary."""
    st = mp.load_state()
    st["sent_threads"] = {conv: "2026-11-02T19:00:00Z"}
    mp.save_state(st)
    pr.reset()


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
    _extract(_mail("m5", conv="c1", frm=LEE), WHOLE)
    assert _levels()["m5"] == "full"


def test_keep_it_private_again_puts_the_thread_back(two):
    tk.show("c1", True)
    assert tk.state("c1")["open"] is True
    out = tk.show("c1", False)
    assert out["ok"] and out["said"].startswith("Done. This thread is private again.")
    assert _levels()["m1"] == _levels()["m2"] == "local" and _store(two)[pr.OPENED] == []
    assert tk.show("c1", False)["ok"] and tk.state("c1")["can"] is True


def test_private_again_puts_back_the_named_thread_alone(two):
    assert tk.show("c1", True)["ok"] and tk.show("c2", True)["ok"]
    assert tk.show("c1", False)["ok"]
    assert _levels() == {"m1": "local", "m2": "local", "m3": "full", "m4": "full"}
    assert [r["conversation_id"] for r in _store(two)[pr.OPENED]] == ["c2"]


def test_a_thread_the_owner_answered_opens_from_its_summary_and_goes_back_to_it(two):
    """His answer lifts applicant mail to Summary: the item still has the
    choice, and the line after it says what the hosted model reads then."""
    _answered()
    assert mp.conversation_level("c1", mp.load_index()) == "summary"
    assert tk.state("c1")["can"] is True
    assert tk.show("c1", True)["said"] == "Done. Claude can read this thread now."
    assert mp.conversation_level("c1", mp.load_index()) == "full"
    assert tk.show("c1", False)["said"] == ("Done. Claude can read only a summary of this thread again. "
                                            "Answers already given from it stay in your chats.")
    assert mp.conversation_level("c1", mp.load_index()) == "summary"


def test_private_again_says_so_when_no_rule_keeps_the_thread_now(two):
    tk.show("c1", True)
    _write_cfg(two, keep_from_frontier={"domains": [], "addresses": [], "admissions": False})
    assert tk.show("c1", False)["said"] == \
        "Done. Claude can still read this thread: none of your rules keeps it private now."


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
    monkeypatch.setattr(ledger, "records", lambda ids, convs, **kw: {"by_conv": {}})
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


@pytest.mark.parametrize("level", ["facts", "summary"])
def test_a_rule_that_keeps_a_person_at_another_level_wins_too(two, level):
    _rules({"text": "Less of Kim's mail.", "match": f"person:{KIM}", "level": level})
    assert tk.state("c1")["why"] == tk.WHY["rule"] and not tk.show("c1", True)["ok"]
    pr.open_thread("c1")
    assert _levels()["m1"] == "full" and _levels()["m2"] == level


@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize("kept_by", ["list", "person", "domain"])
def test_a_quoted_person_counts_as_one_who_wrote(two, kept_by, own):
    """The words of a person the owner keeps private stay private where
    another message quotes them, his own answer included."""
    _extract(_mail("m5", conv="c5", body=QUOTES_LEE, frm=ME if own else COLLEAGUE), QUOTES_LEE, own=own)
    assert tk.state("c5")["can"] is True
    if kept_by == "list":
        _write_cfg(two, keep_from_frontier={"domains": ["third.example.org"], "addresses": [], "admissions": True})
    else:
        _rules({"text": "Lee's mail stays private.", "level": "local",
                "match": f"person:{LEE}" if kept_by == "person" else "domain:third.example.org"})
    now = tk.state("c5")
    assert now["can"] is False and now["why"] == tk.WHY["list" if kept_by == "list" else "rule"]
    assert tk.show("c5", True) == {"ok": False, "said": now["why"]} and _levels()["m5"] == "local"


def test_a_later_message_that_quotes_a_kept_person_stays_private_in_an_open_thread(two):
    _write_cfg(two, keep_from_frontier={"domains": ["third.example.org"], "addresses": [], "admissions": True})
    assert tk.show("c1", True)["ok"]
    _extract(_mail("m5", conv="c1", body=QUOTES_LEE), QUOTES_LEE)
    assert _levels() == {"m1": "full", "m2": "full", "m3": "local", "m4": "local", "m5": "local"}


def test_a_person_of_the_row_on_the_keep_list_counts(two):
    row = {"id": "r1", "conversation_id": "c1", "from_email": "someone@army.mil"}
    assert tk.state("c1", row)["why"] == tk.WHY["list"] and not tk.show("c1", True, row)["ok"]
    held = {"id": "r1", "conversation_id": "c1", "kept_from_frontier": "listed domain mil"}
    said = tk.state("c1", held)
    assert said["can"] is False and said["why"] == "This item was written from private mail, so it stays private."
    assert tk.show("c1", True, {**held, "kept_from_frontier": "", "metadata": {"kept_from_claude": "x"}}) == \
        {"ok": False, "said": tk.WHY["row"]}


def test_a_person_of_the_row_that_a_rule_keeps_counts(two):
    """The row stays private under the rule, so no button promises more."""
    row = {"id": "r1", "conversation_id": "c1", "from_email": LEE}
    assert tk.state("c1", row)["can"] is True
    _rules({"text": "Lee's mail stays private.", "match": f"person:{LEE}", "level": "local"})
    assert tk.state("c1")["can"] is True
    assert tk.show("c1", True, row) == {"ok": False, "said": tk.WHY["rule"]}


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


def test_nothing_is_offered_while_the_owners_rules_cannot_be_read(two):
    (two / pr.STORE_FILE).write_text("{ not json")
    pr.reset()
    assert pr.context()["unread"]
    assert tk.state("c1") == {} and tk.show("c1", True) == {"ok": False, "said": tk.UNKNOWN}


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


def test_a_row_that_is_still_private_after_the_click_says_so(two, monkeypatch):
    """sync_briefs leaves a row's brief for a later tick with no error; the
    item is then as private as before, and the line says it changes later."""
    row = {"id": "r1", "conversation_id": "c1", "thread_brief": mp.thread_brief("c1")}
    monkeypatch.setattr(ledger, "get_open_entries", lambda: [row])
    monkeypatch.setattr(mp, "sync_briefs", lambda **kw: {"rows": 1, "written": 0, "errors": 0})
    assert tk.show("c1", True, row)["said"] == "Done. Claude can read this thread now." + tk.LATER


def test_private_again_writes_the_brief_of_a_closed_row_too(two, monkeypatch):
    tk.show("c1", True)
    row = {"id": "r1", "conversation_id": "c1", "status": "closed", "thread_brief": mp.thread_brief("c1")}
    assert keep_gate.label_level(row) == "full"
    monkeypatch.setattr(ledger, "records", lambda ids, convs, **kw: {"by_conv": {"c1": [{"id": "r1"}]}})
    monkeypatch.setattr(ledger, "get_entry", lambda rid: row)
    monkeypatch.setattr(ledger, "set_metadata", lambda rid, **kw: row.update(kw))
    assert tk.LATER not in tk.show("c1", False)["said"] and keep_gate.label_level(row) == "local"


@pytest.mark.parametrize("status", ["open", "closed"])
def test_private_again_leaves_no_words_with_no_record_left(two, monkeypatch, status):
    tk.show("c1", True)
    row = {"id": "r1", "conversation_id": "c1", "status": status, "thread_brief": mp.thread_brief("c1")}
    said = row["thread_brief"]["messages"][0]["gist"]
    assert said and keep_gate.levels([row])["r1"] == "full"
    monkeypatch.setattr(ledger, "get_open_entries", lambda: [row] if status == "open" else [])
    monkeypatch.setattr(ledger, "records", lambda ids, convs, **kw: {"by_conv": {"c1": [{"id": "r1"}]}})
    monkeypatch.setattr(ledger, "get_entry", lambda rid: row)
    monkeypatch.setattr(ledger, "set_metadata", lambda rid, **kw: row.update(kw))
    monkeypatch.setattr(mp, "_default_graph", lambda: pytest.fail("no mail is read"))
    (rl.store_dir() / mp.EXTRACTIONS).unlink()
    mp._INDEX_CACHE.update(mtime=None, index=None)
    assert not mp.load_index()["by_conv"].get("c1")
    assert tk.show("c1", False) == {"ok": True, "said": tk.RULES_AGAIN}
    assert keep_gate.levels([row])["r1"] == "local" and said not in json.dumps(row)
    # Its level comes back with its records.
    mp.sync_briefs(rows=[row], cap=0)
    assert keep_gate.label_level(row) == "local"
    _extract(_mail("m9", conv="c1"), "See you at nine.")
    mp.sync_briefs(rows=[row], cap=0)
    assert keep_gate.levels([row])["r1"] == "full"


@pytest.mark.parametrize("switch, on", [("off", False), ("shadow", False), ("enforce", True)])
def test_with_no_record_left_the_click_promises_and_takes_nothing_more(two, monkeypatch, switch, on):
    """With the mail gate off no brief is written, so there is no later
    change to wait for. An opened thread keeps the words of its rows."""
    tk.show("c1", True)
    row = {"id": "r1", "conversation_id": "c1", "thread_brief": mp.thread_brief("c1")}
    before = json.dumps(row)
    monkeypatch.setattr(ledger, "get_open_entries", lambda: [row])
    monkeypatch.setattr(ledger, "set_metadata", lambda rid, **kw: row.update(kw))
    (rl.store_dir() / mp.EXTRACTIONS).unlink()
    mp._INDEX_CACHE.update(mtime=None, index=None)
    _write_cfg(two, mail=switch)
    if on:      # its records go between the click and the brief
        tk._briefs("c1", True)
    else:
        assert tk.show("c1", False) == {"ok": True, "said": tk.RULES_AGAIN}
    assert json.dumps(row) == before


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
    """Home with one reply owed on thread `conv` (c1), at the level of its
    mail; `edit` changes the sources."""
    at = SimpleNamespace(conv="c1", edit=lambda src: None)

    def sources(tz=None):
        src = F.sources()
        level = mp.conversation_level(at.conv, mp.load_index())
        for x in (src.replies[1], src.rows["response-r2"]):
            x.update(keep_level=level, conversation_id=at.conv)
        at.edit(src)
        return src
    h = H.Home(FakeFE(), clock=lambda: F.at(13, 10), sources=sources, background=False)
    h.hooks.keep, h.hooks.show = tk.state, tk.show
    at.h, at.env = h, two
    return at


def test_the_item_of_a_kept_thread_has_the_button_and_says_what_it_does(card):
    it = card.h.item(REF)
    assert it["kept"] == "local" and ids(it) == ["outlook", "done", "later", "show"]
    show = it["choices"][-1]
    assert show["label"] == "Show this thread to Tacitus"
    assert show["confirm"] == ("Claude can then read this thread like your other mail, new messages in it too. "
                               "Your other private threads stay private. Files from applicants stay private too. "
                               "You can undo this here, or later in Settings, Models, on your own network.")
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
    assert card.h.act(REF, "show", "c2", card.h.item(REF)["version"])[0]["ok"]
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
    assert card.h.act(REF, "show", "", it["version"])[0] == {"ok": False, "said": I.NO_CHOICE, "item": it}
    assert _levels()["m1"] == "local"


def test_the_click_opens_only_the_thread_the_owner_saw(card):
    """The item stands for another kept thread by the time of the click:
    the click is refused and neither opens. The same with no version."""
    seen = card.h.item(REF)
    card.conv = "c2"
    now = card.h.item(REF)
    assert now["title"] == seen["title"] and ids(now) == ids(seen) and now["version"] != seen["version"]
    for version in (seen["version"], ""):
        out, _after = card.h.act(REF, "show", "", version)
        assert (out["ok"], out["said"], out["item"]["version"]) == (False, I.CHANGED, now["version"])
    assert set(_levels().values()) == {"local"}


def test_an_answered_thread_has_the_choice_at_its_summary(card):
    _answered()
    it = card.h.item(REF)
    assert it["kept"] == "" and ids(it)[-1] == "show"
    out, _after = card.h.act(REF, "show", "", it["version"])
    out, _after = card.h.act(REF, "unshow", "", out["item"]["version"])
    assert out["said"].startswith("Done. Claude can read only a summary") and ids(out["item"])[-1] == "show"


def _kinds(src, kind):
    """An item of `kind` on thread c1."""
    row = {"id": "x1", "conversation_id": "c1", "keep_level": mp.conversation_level("c1", mp.load_index())}
    hit = {"id": f"{kind}:x1", "kind": kind, "label": "", "title": "An item", "_lid": "x1", "_conv": "c1"}
    return I.Found(item=hit, lid="x1", conv="c1", row=None if kind == "closed" else row,
                   closed=row if kind == "closed" else None, keep="local" if row["keep_level"] == "local" else "")


def test_every_item_of_an_open_thread_can_take_it_back_and_the_owners_own_items_can_open_it(two):
    """Show is on the items that stand for work on the thread. Keep it
    private again is on each item of the thread, one closed since too."""
    kinds = ("reply", "question", "item", "proposal", "conversation")
    others = ("closed", "request", "answered", "letter", "case")
    for kind in kinds + others:
        got, _why = I.keep_choice(_kinds(None, kind), tk.state)
        assert [c["id"] for c in got] == (["show"] if kind in kinds else []), kind
    tk.show("c1", True)
    for kind in kinds + others:
        got, _why = I.keep_choice(_kinds(None, kind), tk.state)
        assert [c["id"] for c in got] == ["unshow"], kind


def test_a_to_do_on_a_kept_thread_opens_it_too(card):
    def edit(src):
        src.rows["task-s2"].update(conversation_id="c1", keep_level=mp.conversation_level("c1", mp.load_index()))
        src.replies.pop(1)
    card.edit = edit
    it = card.h.item("item:task-s2")
    assert it["kept"] == "local" and ids(it)[-1] == "show"
    assert card.h.act("item:task-s2", "show", "", it["version"])[0]["ok"] and _levels()["m1"] == "full"


def test_the_undo_stays_when_the_item_closes_or_waits_for_send(card):
    card.h.act(REF, "show", "", card.h.item(REF)["version"])

    def closed(src):
        src.replies.pop(1)
        src.rows.pop("response-r2")
        src.closed.append(F.closed("response-r2", "Data access form", F.at(13), "user_confirmed", "c1"))
    card.edit = closed
    it = card.h.item("closed:response-r2")
    assert ids(it) == ["reopen", "unshow"]
    out, _after = card.h.act("closed:response-r2", "unshow", "", it["version"])
    assert out["ok"] and _levels()["m1"] == "local"

    pr.open_thread("c1")

    def waits(src):
        req = F.request("w50", "send", "Send email", "Re: Data access form", "To Alex Kim")
        req["card"]["actions"][0]["value"] = json.dumps({"conversation_id": "c1"})
        src.requests["waiting"].append(req)
    card.edit = waits
    ref = next(x["ref"] for x in H.build(card.h.sources())["left"] if x.get("title") == "Re: Data access form")
    it = card.h.item(ref)
    assert it["req"]["id"] == "w50" and ids(it)[-1] == "unshow" and "show" not in ids(it)
    assert card.h.act(ref, "unshow", "", it["version"])[0]["ok"] and _levels()["m1"] == "local"


def test_home_is_drawn_again_after_each_click(card, monkeypatch):
    told = []
    monkeypatch.setattr(card.h, "changed", lambda *a: told.append(1))
    out, _after = card.h.act(REF, "show", "", card.h.item(REF)["version"])
    card.h.act(REF, "unshow", "", out["item"]["version"])
    assert len(told) == 2


def test_the_bot_wires_both_hooks_to_the_owners_act(monkeypatch):
    src = bot_source.text()
    assert "_home_of.hooks.keep = _home_keep" in src and "_home_of.hooks.show = _home_show" in src
    bot_source.bind_private_state()
    from preprocessor import thread_keep as mod
    from preprocessor.chatbot import replies
    calls = []
    monkeypatch.setattr(mod, "state", lambda *a: calls.append(("state", *a)) or {"can": True})
    monkeypatch.setattr(mod, "show", lambda *a: calls.append(("show", *a)) or {"ok": True, "said": "Done."})
    row = {"id": "r1"}
    assert replies._home_keep("c1", row) == {"can": True}
    assert replies._home_show("c1", True, row)["ok"] and replies._home_show("c1", False, row)["ok"]
    assert calls == [("state", "c1", row), ("show", "c1", True, row), ("show", "c1", False, row)]


def test_without_the_bots_hooks_the_item_offers_nothing(card):
    card.h.hooks.keep = lambda conv, row: (_ for _ in ()).throw(OSError("x"))
    assert "show" not in ids(card.h.item(REF))
    card.h.hooks.keep, card.h.hooks.show = tk.state, None
    assert card.h.act(REF, "show", "", card.h.item(REF)["version"])[0]["ok"] is False
    assert _levels()["m1"] == "local"
