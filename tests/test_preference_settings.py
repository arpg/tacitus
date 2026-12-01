"""Typed settings in the preference store (preferences.setting), and who
wrote each rule and setting.

  1. A setting is a value code reads, with its provenance: the code's
     default, the owner's, the assistant's (a resident process wrote it)
     or learned (code, with its evidence). A learned value never replaces
     one set in chat.
  2. Only the registered keys exist, and none of them names a policy: the
     names come from where policy lives (the gate switches, the keep
     levels and rules, the tiers and their tasks), so a preference can
     never stand in for one.
  3. Each registered setting's default is the module's own constant, and
     each surface reads it: Home's list lengths and minutes, the reply
     ladder, the urgency horizon (one, shared by every surface, set in one
     line).
  4. A rule says who wrote it; only the owner's closes an item by
     `--user-rule` (his own record says which: test_owner_rules.py), and a
     setting is never a rule to cite.
  5. The daily digest reports a changed setting.

Made-up values, scratch stores, a pinned clock.
"""
from __future__ import annotations

import importlib
import io
import json
import sys
import time
from contextlib import redirect_stdout
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "botcore"))

import home_screen as H  # noqa: E402
import ledger  # noqa: E402
import preferences as P  # noqa: E402
import remote_briefing as RB  # noqa: E402
import urgency as U  # noqa: E402
from botcore.chat import action_requests as AR  # noqa: E402

ZONE = ZoneInfo("America/Denver")
DAY = 86400
NOW = datetime(2026, 11, 23, 13, 10, tzinfo=ZONE).timestamp()   # a Monday


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A scratch store; the process is the resident unless a test says."""
    path = tmp_path / "config" / "preferences.json"
    path.parent.mkdir()
    monkeypatch.setattr(P, "PREFS_FILE", path)
    monkeypatch.setattr(P, "STAGED_FILE", tmp_path / "staged.jsonl")
    monkeypatch.setattr(P, "_is_owner", lambda: False)
    P._SETTINGS_CACHE.clear()
    monkeypatch.setenv("TZ", "America/Denver")
    time.tzset()
    yield path
    P._SETTINGS_CACHE.clear()
    monkeypatch.undo()
    time.tzset()


def cli(*argv) -> tuple[int, dict]:
    out = io.StringIO()
    with redirect_stdout(out):
        rc = P.main(list(argv))
    text = out.getvalue().strip()
    try:
        return rc, json.loads(text)
    except ValueError:
        return rc, json.loads(text.splitlines()[-1])


# ── 1. a value with who set it ────────────────────────────────────────

def test_a_setting_is_the_code_default_until_someone_sets_it(store):
    got = P.setting("home.left_max", 30)
    assert got == P.Setting("home.left_max", 30, "default")
    rc, out = cli("set-setting", "--key", "home.left_max", "--value", "12", "--quote", "show me twelve")
    assert rc == 0 and out["set"]["provenance"] == "assistant" and out["set"]["quote"] == "show me twelve"
    assert P.setting("home.left_max", 30) == P.Setting("home.left_max", 12, "assistant")
    rc, out = cli("reset-setting", "--key", "home.left_max")
    assert rc == 0 and P.setting("home.left_max", 30).provenance == "default"


def test_the_owners_process_sets_his_value_and_a_resident_needs_his_words(store, monkeypatch):
    rc, out = cli("set-setting", "--key", "home.left_max", "--value", "12")
    assert rc == 2 and "--quote" in out["error"]
    monkeypatch.setattr(P, "_is_owner", lambda: True)
    rc, out = cli("set-setting", "--key", "home.left_max", "--value", "12", "--source", "edit")
    assert rc == 0 and P.setting("home.left_max", 30).provenance == "owner"


def test_a_learned_value_carries_its_evidence_and_never_replaces_one_set_in_chat(store):
    with pytest.raises(ValueError):
        P.learn_setting("home.minutes.reply", 14, "")
    P.learn_setting("home.minutes.reply", 14, "median of 31 replies sent from Home")
    got = P.setting("home.minutes.reply", 10)
    assert got.value == 14 and got.provenance == "learned"
    assert P.load()["settings"]["home.minutes.reply"]["evidence"] == "median of 31 replies sent from Home"
    cli("set-setting", "--key", "home.minutes.reply", "--value", "8", "--quote", "replies take me eight minutes")
    with pytest.raises(ValueError, match="set in chat"):
        P.learn_setting("home.minutes.reply", 20, "median of 40 replies")
    assert P.setting("home.minutes.reply", 10).value == 8


def test_each_kind_takes_its_shape_and_refuses_others(store):
    assert P.check_value("urgency.soon", "2 workdays") == {"days": 2, "count": "workdays"}
    assert P.check_value("urgency.soon", "48 hours") == {"days": 2, "count": "clock"}
    assert P.check_value("urgency.soon.home", "3 calendar days") == {"days": 3, "count": "days"}
    assert P.check_value("urgency.soon", "none") is None
    assert P.check_value("reply.ladder", "1,3,5") == {"draft": 1, "name": 3, "ask": 5}
    for key, bad in (("reply.ladder", "5,3,1"), ("urgency.soon.home", "36 hours"), ("home.left_max", 0),
                     ("home.minutes.item", "lots"), ("urgency.waited.requests", 99)):
        with pytest.raises(ValueError):
            P.check_value(key, bad)
    rc, out = cli("set-setting", "--key", "reply.ladder", "--value", "5,3,1", "--quote", "x")
    assert rc == 2 and "rise" in out["error"]
    # a hand edit its kind refuses is the code default
    P.update(lambda d: d["settings"].update({"home.left_max": {"value": -4, "provenance": "owner"}}))
    assert P.setting("home.left_max", 30) == P.Setting("home.left_max", 30, "default")


def test_a_setting_is_read_again_once_the_store_changes(store):
    assert P.setting("home.done_max", 40).value == 40
    data = json.loads(store.read_text()) if store.exists() else P._empty()
    data["settings"] = {"home.done_max": {"value": 7, "provenance": "owner"}}
    store.write_text(json.dumps(data))
    assert P.setting("home.done_max", 40).value == 7


def test_a_sandboxed_turn_stages_a_setting_and_the_replay_checks_the_words(store, monkeypatch):
    assert "set-setting" in P.STAGED_VERBS["preferences"] and "reset-setting" in P.STAGED_VERBS["preferences"]
    argv = ["set-setting", "--key", "home.left_max", "--value", "9", "--quote", "nine is plenty"]
    assert P.claimed_words("preferences", argv) == "nine is plenty"
    assert P.claimed_words("preferences", ["reset-setting", "--key", "home.left_max"]) is None
    P.stage("preferences", argv)
    res = P.apply_staged("Honestly nine is plenty for that list.")
    assert [r["argv"][0] for r in res["applied"]] == ["set-setting"]
    # the replay runs as the resident: what it writes is the assistant's
    assert P.setting("home.left_max", 30) == P.Setting("home.left_max", 9, "assistant")
    P.stage("preferences", argv)
    assert P.apply_staged("something else")["refused"][0]["why"].startswith("the quoted words")


# ── 2. no setting names a policy ──────────────────────────────────────

def _policy_names() -> set[str]:
    """Read from where each policy lives, not from preferences.py."""
    import autonomy_tiers
    import policy_switches
    import privacy_rules
    names = set(policy_switches.SWITCHES)
    names |= set(privacy_rules.LEVELS) | {privacy_rules.SCOPE} | set(privacy_rules.DEFAULT_IDS)
    names |= set(privacy_rules.FIXED_IDS) | set(privacy_rules.MATCHES)
    names |= set(autonomy_tiers.TIERS) | set(autonomy_tiers.DEFAULT_TASKS)
    tiers = json.loads((REPO / "config" / "autonomy-tiers.json").read_text())
    names |= set(tiers["task_tiers"]) | {k for k in tiers if not k.startswith("_")}
    return names


def test_no_setting_names_a_policy_and_a_policy_name_reads_no_value(store):
    names = _policy_names()
    assert names <= P.policy_names()
    for key in P.SETTINGS:
        parts = {key, *key.split("."), *[p for seg in key.split(".") for p in seg.split("_")]}
        assert not parts & names, key
        assert not P.is_policy_key(key), key
    # a policy's name, written into the store by hand, still reads nothing
    P.update(lambda d: d["settings"].update({n: {"value": "full", "provenance": "owner"} for n in names}))
    for name in sorted(names):
        assert P.is_policy_key(name), name
        with pytest.raises(KeyError):
            P.setting(name, "default")
        rc, out = cli("set-setting", "--key", name, "--value", "1", "--quote", "x")
        assert rc == 2 and "not a setting" in out["error"], name
    for key in ("privacy.level", "keep.full", "tiers.send_email", "drafting", "guestless_events.on"):
        assert P.is_policy_key(key), key
        with pytest.raises(ValueError):
            P.set_setting(P._empty(), key, 1, provenance="owner")


# ── 3. defaults are the modules' constants, and each surface reads them ─

def test_each_settings_default_is_its_modules_constant():
    for key, spec in P.SETTINGS.items():
        mod = importlib.import_module(spec.module)
        value = getattr(mod, spec.name)
        want = value[spec.entry] if spec.entry else value
        assert P.code_default(key) == want, key
    assert set(H.MINUTES) == {k.rsplit(".", 1)[1] for k in P.SETTINGS if k.startswith("home.minutes.")}
    assert set(U.HORIZONS) == {k.rsplit(".", 1)[1] for k in P.SETTINGS if k.startswith("urgency.soon.")}
    assert set(U.WAITED) == {k.rsplit(".", 1)[1] for k in P.SETTINGS if k.startswith("urgency.waited.")}


def _home(**over) -> H.Sources:
    src = H.Sources(now=NOW, zone=ZONE, rows={}, **over)
    src.cases = []
    return src


def _set(key, value):
    P.update(lambda d: P.set_setting(d, key, value, provenance="owner"))


def test_home_reads_its_list_length_and_minutes_from_the_settings(store):
    replies = [{"id": f"r{n}", "subject": f"Subject {n}", "age_days": 4, "conversation_id": f"c{n}"}
               for n in range(5)]
    assert len(H.left(_home(replies=replies))) == 5
    _set("home.left_max", 2)
    _set("home.minutes.reply", 15)
    got = H.left(_home(replies=replies))
    assert len(got) == 2 and {x["mins"] for x in got} == {15}


def test_the_ladder_is_read_from_its_setting_everywhere(store):
    assert ledger.reply_ladder() == {"draft": 1, "name": 3, "ask": 5}
    _set("reply.ladder", "2,4,6")
    assert [ledger.reply_rung(a) for a in (1, 2, 4, 6)] == ["", "draft", "name", "ask"]
    assert H._reply_min_days() == 2
    src = _home(replies=[{"id": "r1", "subject": "One day", "age_days": 1, "conversation_id": "c1"},
                         {"id": "r2", "subject": "Two days", "age_days": 2, "conversation_id": "c2"}])
    assert [x["title"] for x in H.left(src)] == ["Two days"]


def test_one_shared_horizon_moves_every_surface(store, monkeypatch):
    tue = datetime(2026, 11, 24, 23, 59, 59, tzinfo=ZONE).timestamp()
    wed = datetime(2026, 11, 25, 23, 59, 59, tzinfo=ZONE).timestamp()
    thu = datetime(2026, 11, 26, 23, 59, 59, tzinfo=ZONE).timestamp()
    req = {"kind": "card", "card": {"kind": "send"}, "posted_at": NOW - 60}
    # One horizon by default: through the second working day, everywhere.
    assert (H._urgency(wed, NOW), H._urgency(thu, NOW)) == ("soon", "calm")
    assert AR.urgency(req, True, {"due": "2026-11-25"}, NOW)["urgency"] == "soon"
    assert AR.urgency(req, True, {"due": "2026-11-26"}, NOW)["urgency"] == "calm"
    assert RB._soon_refs({"a": {"due": "2026-11-25"}, "b": {"due": "2026-11-26"}},
                         date(2026, 11, 23), set()) == ["a"]
    # The owner's one choice is one line: urgency.SHARED (or its setting).
    monkeypatch.setattr(U, "SHARED", U.Horizon(1, "workdays"))
    assert H._urgency(tue, NOW) == "soon" and H._urgency(thu, NOW) == "calm"
    assert AR.urgency(req, True, {"due": "2026-11-25"}, NOW)["urgency"] == "calm"
    assert RB._soon_refs({"a": {"due": "2026-11-26"}}, date(2026, 11, 23), set()) == []
    monkeypatch.setattr(U, "SHARED", None)
    _set("urgency.soon", "3 days")
    assert H._urgency(thu, NOW) == "soon"
    _set("urgency.soon", "none")
    _set("urgency.soon.home", "4 days")
    assert H._urgency(thu, NOW) == "soon" and AR.urgency(req, True, {"due": "2026-11-27"}, NOW)["urgency"] == "calm"


def test_the_waits_and_the_edges_follow_their_settings(store):
    req = {"kind": "card", "card": {"kind": "send"}, "posted_at": NOW - 2 * DAY}
    assert AR.urgency(req, True, {}, NOW)["urgency"] == "calm"
    _set("urgency.waited.requests", 2)
    assert AR.urgency(req, True, {}, NOW)["why"] == "waited"
    assert H._fire("calm", NOW + 2 * DAY - 1, NOW) is False
    _set("urgency.fire", "2 clock days")
    assert H._fire("calm", NOW + 2 * DAY - 1, NOW) is True


def test_the_urgency_table_holds_the_shared_horizon_and_each_surfaces_own_row():
    assert U.HORIZONS == {"home": (2, "clock"), "cases": (2, "clock"), "requests": (2, "workdays"),
                          "briefing": (3, "days")}
    assert (U.SHARED, U.FIRE, U.EXPIRES, U.WAITED) == ((2, "workdays"), (1, "clock"), (1, "clock"),
                                                      {"home_reply": 3, "requests": 3})
    assert U.as_horizon({"days": 2, "count": "workdays"}) == (2, "workdays")
    assert U.as_horizon([2, "fortnights"]) is None and U.as_horizon(None) is None


def test_a_broken_resolver_falls_back_to_the_code_defaults():
    saved = U._resolver
    try:
        U.use(lambda key, default: 1 / 0)
        assert U.horizon("home") == U.SHARED and U.waited_days("requests") == 3
        U.use(lambda key, default: "two days")
        assert U.horizon("requests") == U.HORIZONS["requests"]
    finally:
        U.use(saved)


# ── 4. who wrote a rule, and which rule closes an item ────────────────

def test_a_rule_says_who_wrote_it(store, monkeypatch):
    rc, out = cli("add", "--kind", "avoid", "--scope", "mail-triage", "--text", "Print shop receipts are no work.",
                  "--quote", "print shop receipts are noise", "--source", "chat")
    assert rc == 0 and out["added"]["provenance"] == "assistant"
    monkeypatch.setattr(P, "_is_owner", lambda: True)
    rc, out = cli("add", "--kind", "avoid", "--scope", "mail-triage", "--text", "Parking notices are no work.",
                  "--source", "edit")
    assert out["added"]["provenance"] == "owner"


def test_only_the_owners_rule_is_one_a_close_may_cite(store, monkeypatch, tmp_path):
    import owner_rules
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    owner_rules._CACHE.clear()

    def add(rid, **extra):
        P.update(lambda d: d["rules"].append({"id": rid, "kind": "avoid", "scopes": ["mail-triage"],
                                              "text": "No work.", "status": "active", **extra}))
    add("by-owner", provenance="owner")
    add("by-assistant", provenance="assistant")
    add("from-before")
    _set("home.left_max", 5)
    # A resident process cannot read the owner's record: no rule is his there.
    assert ledger.active_rule("by-owner") is None and ledger.find_rule("by-assistant")["id"] == "by-assistant"
    monkeypatch.setattr(owner_rules, "_owner", lambda: True)
    assert ledger.active_rule("by-owner")["id"] == "by-owner"
    assert ledger.active_rule("from-before")["id"] == "from-before"
    assert ledger.active_rule("by-assistant") is None
    # a setting is never a rule to cite
    assert ledger.active_rule("home.left_max") is None


# ── 5. the digest ─────────────────────────────────────────────────────

def test_the_digest_reports_a_changed_setting(store):
    data = P.load()
    report, seen = P.digest(data, None)
    assert "settings" not in report
    P.update(lambda d: P.set_setting(d, "home.left_max", 12, provenance="assistant", quote="twelve"))
    report, seen = P.digest(P.load(), seen)
    assert report["settings"] == [{"key": "home.left_max", "value": 12, "provenance": "assistant"}]
    text = P.render_digest(report)
    assert "*Settings changed (1)*" in text and "home.left_max = 12 _via the assistant_" in text
    assert P._cursor_shape(json.loads(json.dumps(seen))) == seen
    report, seen = P.digest(P.load(), seen)
    assert report == {"added": [], "retired": []}
    P.update(lambda d: P.reset_setting(d, "home.left_max"))
    report, _ = P.digest(P.load(), seen)
    assert "back to the default" in P.render_digest(report)


def test_the_listing_names_each_setting_with_its_value_and_who_set_it(store):
    P.update(lambda d: P.set_setting(d, "urgency.soon", "2 workdays", provenance="owner"))
    rc, out = cli("settings", "--json")
    rows = {r["key"]: r for r in out["settings"]}
    assert set(rows) == set(P.SETTINGS)
    assert rows["urgency.soon"]["value"] == {"days": 2, "count": "workdays"}
    assert rows["urgency.soon"]["provenance"] == "owner"
    assert rows["home.left_max"] == {"key": "home.left_max", "value": 30, "provenance": "default", "default": 30,
                                     "kind": "count", "says": "the most items Left for you shows"}


def test_the_listing_says_a_setting_that_is_none_in_plain_words(store):
    out = io.StringIO()
    with redirect_stdout(out):
        assert P.main(["settings"]) == 0
    text = out.getvalue()
    assert "home.day_ends = not set: uses your working hours  (code default)" in text
    assert "null" not in text
    P.update(lambda d: P.set_setting(d, "urgency.soon", "none", provenance="owner"))
    out = io.StringIO()
    with redirect_stdout(out):
        P.main(["settings"])
    assert "urgency.soon = not set: each place keeps its own  (" in out.getvalue()


def test_a_store_with_settings_keeps_them_through_another_write(store):
    _set("home.held_max", 9)
    P.update(lambda d: P.add_calibration(d, scope="home", note="a vote"))
    raw = json.loads(store.read_text())
    assert raw["settings"]["home.held_max"]["value"] == 9 and len(raw["calibration"]) == 1
    # a store with no settings keeps its old shape
    P.update(lambda d: P.reset_setting(d, "home.held_max"))
    assert "settings" not in json.loads(store.read_text())


# ── 6. the local briefing planner reads the drafting rules ────────────

def test_the_local_planner_reads_the_drafting_rules_beside_its_own(store, monkeypatch):
    monkeypatch.setattr(P, "_is_owner", lambda: True)
    for kind, scope, text, rid in (("avoid", "mail-triage", "Seminar mail is no work.", "seminars"),
                                   ("fact", "*", "Signs as Kit.", "signs-kit"),
                                   ("avoid", "drafting", "Never promise a date for a draft.", "no-dates"),
                                   ("prefer", "scheduling", "Mornings for calls.", "mornings")):
        cli("add", "--kind", kind, "--scope", scope, "--text", text, "--id", rid, "--date", "2026-11-01")
    P.update(lambda d: P.add_calibration(d, scope="drafting", note="A reply about a kept thread."))
    P.update(lambda d: P.add_calibration(d, scope="mail-triage", note="Seminars were right to skip."))
    got = RB._rules()
    head, _, tail = got.partition("## User rules (scopes: drafting)")
    # the briefing's block as before: its scopes, its calibration
    assert head == P.render(["briefing", "mail-triage"]) + "\n"
    assert "Seminars were right to skip." in head and "Signs as Kit." in head
    # then the drafting rules it left out, with no calibration note
    assert "Never promise a date for a draft." in tail
    assert "Signs as Kit." not in tail and "kept thread" not in got and "Mornings" not in got
    big = P._empty()
    for n in range(300):
        P.add_rule(big, kind="avoid", scopes=["drafting"], text=f"Drafting rule {n}.", rule_id=f"d{n}",
                   date_str="2026-11-01")
    monkeypatch.setattr(P, "load", lambda path=None: big)
    assert len(RB._rules()) <= RB.DRAFTING_RULES_MAX
