"""keep_gate: the one check every path asks before a hosted model works an
item with no owner asking (docs/llm-lanes.md 2.3). The level an item says
itself, the level of the mail's records and the keep list, and the check
failing closed. All mail here is made up; the store is a temporary
private dir."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import keep_gate  # noqa: E402
import owner_trust  # noqa: E402
import remote_llm as rl  # noqa: E402


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A private dir with a keep list and one record of a thread kept on the
    machine: a review system's notice from a listed domain."""
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "config" / "user-profile.json").write_text(json.dumps({"email": "owner@example.edu"}))
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setattr(rl, "_owner", lambda: True)
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "enforce",
           "shadow_until": "2099-01-01",
           "keep_from_frontier": {"domains": ["reviews.example.org"], "addresses": []}}
    owner_trust.write_owner_file(d / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
    store = d / "remote-llm"
    store.mkdir(mode=0o700)
    rec = {"key": "k-kept", "id": "m-kept", "conversation_id": "c-kept", "status": "ok",
           "from": "notices@reviews.example.org", "subject": "Review confirmation",
           "keep_from_frontier": "listed domain reviews.example.org",
           "result": {"summary": "A review is due.", "ask": "Submit the review.", "state": "todo"}}
    plain = {"key": "k-plain", "id": "m-plain", "conversation_id": "c-plain", "status": "ok",
             "from": "pat@example.edu", "subject": "Slides", "result": {"summary": "Slides."}}
    (store / "extractions.jsonl").write_text("\n".join(json.dumps(r) for r in (rec, plain)) + "\n")
    import mail_privacy
    mail_privacy._INDEX_CACHE.update(mtime=None, index=None)
    import privacy_rules
    privacy_rules.reset()
    yield d
    privacy_rules.reset()


def test_what_an_item_says_itself():
    assert keep_gate.label_level({"id": "row-1"}) == "full"
    # The live briefing's copy of a kept row: the label sits on the row.
    assert keep_gate.label_level({"id": "kept-x", "kept_from_claude": "listed domain x.example"}) == "facts"
    # The ledger's own row: the label sits in its metadata.
    assert keep_gate.label_level({"id": "kept-x", "metadata": json.dumps(
        {"kept_from_frontier": "keep list"})}) == "facts"
    # A thread brief that names its level, in code or in plain words.
    assert keep_gate.label_level({"thread_brief": {"keep_level": "local"}}) == "local"
    assert keep_gate.label_level({"brief": {"kept_level": "Summary",
                                            "kept_from_frontier": "admissions"}}) == "summary"
    # A reply-queue entry's flag.
    assert keep_gate.label_level({"id": "q", "kept": True}) == "facts"
    assert keep_gate.stricter("summary", "facts", "full") == "facts"
    assert keep_gate.may_hand_off("summary") and keep_gate.may_hand_off("full")
    assert not keep_gate.may_hand_off("facts") and not keep_gate.may_hand_off("local")
    assert not keep_gate.may_hand_off(None) and not keep_gate.may_hand_off("")


def test_the_records_and_the_keep_list_decide_what_a_label_misses(store):
    rows = [
        # The row as the remote briefing once saw it: no label at all.
        {"id": "kept-a", "conversation_id": "c-kept", "source_message_id": "m-kept"},
        # A row whose sender is on the keep list, no record yet.
        {"id": "row-b", "from_email": "editor@reviews.example.org"},
        # Ordinary mail.
        {"id": "row-c", "conversation_id": "c-plain", "source_message_id": "m-plain"},
        # A row from no mail.
        {"id": "row-d"},
    ]
    assert keep_gate.levels(rows) == {"kept-a": "local", "row-b": "local", "row-c": "full", "row-d": "full"}
    # A hand-off item, as the queue holds it.
    ok, kept = keep_gate.split_handoffs([
        {"conversation_id": "c-kept", "ledger_id": "kept-a", "keep_level": ""},
        {"conversation_id": "c-plain", "ledger_id": "row-c", "keep_level": "full"}])
    assert [i["ledger_id"] for i in ok] == ["row-c"]
    assert [(i["ledger_id"], i["keep_level"]) for i in kept] == [("kept-a", "local")]
    assert keep_gate.refusal([], conversation_id="c-kept") == keep_gate.KEPT_REFUSAL
    assert keep_gate.refusal([{"id": "row-c", "conversation_id": "c-plain"}], conversation_id="c-plain") == ""


def test_everyone_who_has_asked_on_a_row_counts_for_its_level(store):
    """No record of the thread: the keep list alone decides, and it reads
    the people who asked before the one the row names now."""
    listed = "editor@reviews.example.org"
    rows = [
        {"id": "row-a", "conversation_id": "c-new", "from_email": "sam@example.org", "earlier_senders": [listed]},
        # the ledger's raw row keeps the key in its metadata
        {"id": "row-b", "conversation_id": "c-new", "from_email": "sam@example.org",
         "metadata": json.dumps({"earlier_senders": [listed]})},
        {"id": "row-c", "conversation_id": "c-new", "from_email": "sam@example.org",
         "earlier_senders": ["pat@example.org"]},
    ]
    empty = (rl.config(), {"by_id": {}, "by_conv": {}}, {})
    for records in (None, empty):
        assert keep_gate.levels(rows, records=records) == {
            "row-a": "local", "row-b": "local", "row-c": "full"}


KIM, LEE, ME = "kim@lab.example.net", "lee@other.example.net", "owner@example.edu"


def _level(item, *rules, unread=False, **cfg_over):
    """The level of an item whose mail has no record, with these rules in
    force: (match, value, level), the newest first."""
    import privacy_rules as pr
    cfg = {**rl.config(), **cfg_over}
    given = [{"id": f"r{i}", "match": m, "value": v, "level": lv} for i, (m, v, lv) in enumerate(rules)]
    ctx = pr.build_context(cfg, rules=given + pr.effective({"rules": []}), own_convs=(), engaged=(), user={ME})
    records = (cfg, {"by_id": {}, "by_conv": {}}, {**ctx, "unread": unread})
    return keep_gate.levels([{"id": "row", **item}], records=records, strict=True)["row"]


@pytest.mark.parametrize("item", [
    {"from_email": KIM}, {"from_email": "Kim Doe <Kim@Lab.example.net>"}, {"sender": {"address": KIM}},
    {"from": {"emailAddress": {"address": KIM}}}, {"from_email": LEE, "cc": [KIM]},
    {"from_email": LEE, "to": f"{LEE}, Kim Doe <{KIM}>"},
    {"from_email": LEE, "earlier_senders": [KIM]},
    {"from_email": LEE, "metadata": json.dumps({"earlier_senders": [KIM]})}])
@pytest.mark.parametrize("rule", [("person", KIM), ("domain", "example.net"), ("domain", "lab.example.net")])
@pytest.mark.parametrize("level", ["local", "facts"])
def test_a_rule_for_a_person_or_a_domain_holds_with_no_record(store, item, rule, level):
    assert _level(item) == "full"
    assert _level(item, (*rule, level)) == level
    assert _level({**item, "keep_level": "local"}, (*rule, level)) == "local"
    assert _level({"from_email": "sam@example.org"}, (*rule, level)) == "full"


def test_a_rule_by_name_is_held_to_the_name_an_item_gives(store):
    rule = ("name", "Kim Doe", "local")
    for item in ({"from_name": "Doe, Kim", "from_email": LEE}, {"from_name": "Kim Doe"}, {"who": "Kim Doe"},
                 {"from": {"name": "Kim Doe", "address": LEE}}):
        assert _level(item, rule) == "local", item
    assert _level({"from_name": "Lee Roe", "from_email": LEE}, rule) == "full"


def test_the_users_own_address_and_a_colleague_copied_keep_nothing(store):
    """A rule for the user's own domain is for the others there."""
    own = ("domain", "example.edu", "local")
    assert _level({"from_email": LEE, "to": [ME]}, own) == "full"
    assert _level({"from_email": ME}, own) == "full"
    assert _level({"from_email": ME, "to": [LEE]}, ("person", ME, "local")) == "full"
    assert _level({"from_email": "pat@example.edu"}, own) == "local"
    # someone no rule names is copied: the item stays ordinary
    assert _level({"from_email": LEE, "cc": ["pat@example.edu", ME]}, ("person", KIM, "local")) == "full"


def test_an_open_person_in_a_closed_domain_reads_as_in_their_mail(store):
    """The same answer as privacy_rules.decide gives a message: the rule
    that opens a person is for what that person sends."""
    import privacy_rules as pr
    rules = [("person", KIM, "summary"), ("domain", "example.net", "local")]
    cfg = rl.config()
    ctx = pr.build_context(cfg, rules=[{"id": f"r{i}", "match": m, "value": v, "level": lv}
                                       for i, (m, v, lv) in enumerate(rules)], own_convs=(), engaged=(), user={ME})
    for sender, copied, want in ((KIM, [], "summary"), (KIM, [LEE], "summary"), (LEE, [], "local"),
                                 (LEE, [KIM], "local"), ("sam@example.org", [KIM], "local")):
        assert _level({"from_email": sender, "cc": copied}, *rules) == want, (sender, copied)
        assert pr.decide({"participants": [sender, *copied]}, sender=sender, ctx=ctx)["level"] == want


def test_with_no_local_model_the_rules_change_no_item(store):
    rule = ("person", KIM, "local")
    assert _level({"from_email": KIM}, rule) == "local"
    assert _level({"from_email": KIM}, rule, endpoint="", model="") == "full"


def test_an_item_with_a_person_is_kept_while_the_rules_cannot_be_read(store):
    assert _level({"from_email": LEE}, unread=True) == "facts"
    assert _level({"from_email": KIM}, ("person", KIM, "local"), unread=True) == "local"
    assert _level({"title": "Water the plants"}, unread=True) == "full"


def test_the_stored_rules_reach_every_lane_with_no_mail_read(store, monkeypatch):
    """The rules as the owner's store holds them, through the calls the
    lanes make."""
    import mail_privacy as mp
    import preferences as prefs
    import privacy_rules as pr
    monkeypatch.setattr(mp, "_default_graph", lambda: pytest.fail("no mail is read"))
    rows = [{"id": "row-a", "from_email": KIM}, {"id": "row-b", "from_email": LEE}]
    assert keep_gate.levels(rows) == {"row-a": "full", "row-b": "full"}
    data = {"version": 1, "rules": [], "calibration": []}
    pr.seed(data)
    prefs.add_rule(data, kind="instruction", scopes=["privacy"], text="Mail from Kim stays private.", quote="x",
                   source="chat", match=f"person:{KIM}", level="local", date_str="2026-11-01")
    pr.change(lambda d: d.update(rules=data["rules"]))
    pr.reset()
    assert keep_gate.levels(rows) == {"row-a": "local", "row-b": "full"}
    ok, kept = keep_gate.split_handoffs([dict(r) for r in rows])
    assert [r["id"] for r in ok] == ["row-b"] and [r["id"] for r in kept] == ["row-a"]
    assert keep_gate.refusal([rows[0]]) == keep_gate.KEPT_REFUSAL and keep_gate.refusal([rows[1]]) == ""


def test_a_rule_joins_the_record_of_the_mail_and_never_replaces_it(store):
    """The record keeps this thread at facts (applicant mail under the
    rules of the case). No rule for a person opens what it keeps; a
    stricter one still lowers it."""
    import privacy_rules as pr
    rec = {"key": "k-1", "id": "m-1", "conversation_id": "c-1", "status": "ok", "from": "sam@example.org",
           "subject": "Your group",
           "keep_facts": {"topic": True, "participants": ["sam@example.org"]}, "result": {}}
    cfg = rl.config()

    def level(item, kept_at, *rules):
        given = [{"id": f"r{i}", "match": m, "value": v, "level": lv} for i, (m, v, lv) in enumerate(rules)]
        topic = {"id": "t", "match": "topic", "value": "admissions", "level": kept_at}
        ctx = pr.build_context(cfg, rules=[*given, topic], own_convs=(), engaged=(), user={ME})
        index = {"by_id": {"m-1": rec}, "by_conv": {"c-1": [rec]}}
        return keep_gate.levels([{"id": "row", "source_message_id": "m-1", **item}],
                                records=(cfg, index, ctx), strict=True)["row"]
    for kept_at in ("facts", "summary"):
        assert level({}, kept_at) == kept_at
        assert level({"from_email": KIM}, kept_at) == kept_at, "no rule names the sender"
        for opened in ("full", "summary"):
            assert level({"from_email": KIM}, kept_at, ("person", KIM, opened)) == kept_at
        for rule in (("person", KIM), ("domain", "example.net")):
            assert level({"from_email": KIM}, kept_at, (*rule, "local")) == "local"
    assert level({"from_email": KIM}, "summary", ("person", KIM, "facts")) == "facts"


def test_a_cut_copy_of_an_item_keeps_its_people(store):
    """A candidate, a hand-off and a reply-queue entry hold a few of the
    item's fields: people() is the part the check needs."""
    for item in ({"from_email": KIM}, {"from_email": LEE, "cc": [{"address": KIM}]}, {"from_email": LEE, "to": KIM},
                 {"from_email": LEE, "metadata": json.dumps({"earlier_senders": [KIM]})}):
        assert _level(keep_gate.people(item), ("person", KIM, "local")) == "local", item
        assert _level(keep_gate.people(item)) == "full"
    # The copy names another sender: the item's own reads as an earlier one.
    assert keep_gate.people({"from_email": KIM}, sender=LEE) == {"from": LEE, "earlier_senders": [KIM]}
    assert keep_gate.people({"from_email": KIM}, sender=KIM) == {"from": KIM}
    assert keep_gate.people({"from_email": KIM}, sender="") == {"earlier_senders": [KIM]}
    assert keep_gate.people({"title": "Water the plants"}) == {}


def test_the_check_fails_closed(monkeypatch):
    def broken():
        raise OSError("store locked")
    monkeypatch.setattr(keep_gate, "_records", broken)
    rows = [{"id": "a", "conversation_id": "c"}, {"id": "b", "source_message_id": "m"}, {"id": "c"}]
    assert keep_gate.levels(rows) == {"a": "local", "b": "local", "c": "full"}
    assert keep_gate.levels([{"id": "d", "from_email": LEE}]) == {"d": "local"}
    with pytest.raises(OSError):
        keep_gate.levels(rows, strict=True)
    # One item's records that cannot be read keep that item local.
    seen = keep_gate.levels(rows, records=lambda i: 1 / 0)
    assert seen == {"a": "local", "b": "local", "c": "full"}
    assert keep_gate.refusal([], conversation_id="c-any") == keep_gate.KEPT_REFUSAL
    marked = keep_gate.mark_kept([{"id": "q", "conversation_id": "c", "kept": False}])
    assert marked[0]["kept"] is True and marked[0]["keep_level"] == "local"


def test_the_briefing_rows_carry_the_level_every_lane_reads(monkeypatch):
    """preprocess stamps each kept row in the briefing JSON (the lanes on
    Claude or Codex read it), and the ledger's own kept test reads the
    stamp, so the reply queue's `kept` agrees."""
    import ledger
    import preprocess
    monkeypatch.setattr(keep_gate, "_records", lambda: (
        lambda i: {"c-kept": "local", "c-summary": "summary"}.get(i.get("conversation_id"), "full")))
    rows = [{"id": "kept-a", "conversation_id": "c-kept"}, {"id": "row-b", "conversation_id": "c-summary"},
            {"id": "row-c", "conversation_id": "c-plain"}]
    preprocess._mark_keep(rows)
    assert rows[0]["keep_level"] == "local" and rows[0]["kept_level"] == "Kept on your machine"
    assert rows[1]["kept_level"] == "Summary" and "keep_level" not in rows[2]
    assert ledger.kept_thread(rows[0]) and not ledger.kept_thread(rows[1]) and not ledger.kept_thread(rows[2])
