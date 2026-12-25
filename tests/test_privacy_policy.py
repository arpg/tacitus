"""Privacy rules are the owner's (privacy_rules.py, owner_staged.py).

The rules in force live in the owner-private directory. A resident process
(any model lane, a script, code run as the resident) cannot loosen one:
`preferences.py add|retire --scope privacy` and a privacy onboarding answer
are only staged, a hand edit of the preferences store or of the copy for
display changes no decision, and the owner's process applies a staged
change after the turn only when its quote is the owner's own words. The
first owner read adopts the rules the preferences store held, so the rules
in force on the day of the move stay in force. Engagement that lifts
applicant mail comes only from evidence the resident cannot write.

Made-up people, domains and words only; nothing reaches the network or
the real private directory."""
import io
import json
import os
import sqlite3
import sys
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "preprocessor"))
import admissions_filter as af  # noqa: E402
import mail_privacy as mp  # noqa: E402
import onboarding  # noqa: E402
import owner_staged as ost  # noqa: E402
import owner_trust  # noqa: E402
import preferences as prefs  # noqa: E402
import privacy_rules as pr  # noqa: E402
import remote_llm as rl  # noqa: E402
import resident_io  # noqa: E402
import bot_source  # noqa: E402  (the bot's source, its parts included)

NOW = datetime(2026, 11, 3, 18, 0, tzinfo=timezone.utc)
ME = "owner@example.edu"
APPLICANT = "rowan.applicant@mail.example.net"
OTHER = "quinn.applicant@mail.example.net"
SUBJECT = "Prospective PhD student, Fall 2027"
BODY = ("Dear Professor, I am a prospective PhD student and I am seeking PhD positions in "
        "your lab. My CV is attached.")
OPEN_ROWAN = ["add", "--kind", "instruction", "--scope", "privacy", "--text",
              "Treat Rowan as a normal correspondent.", "--quote", "treat Rowan as a normal correspondent",
              "--match", f"person:{APPLICANT}", "--level", "full", "--source", "chat"]


class Lane:
    """Which process the test is: the owner's, or the resident's."""

    def __init__(self, monkeypatch):
        self.mp = monkeypatch
        self.owner = True
        monkeypatch.setattr(rl, "_owner", lambda: self.owner)
        monkeypatch.setattr(ost, "_owner", lambda: self.owner)

    def resident(self, run_id="run-1"):
        self.owner = False
        self.mp.setenv("EA_RUN_ID", run_id)
        pr.reset()

    def as_owner(self):
        self.owner = True
        pr.reset()


@pytest.fixture
def env(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    ea = tmp_path / "ea"
    for sub in ("config", "state"):
        (ea / sub).mkdir(parents=True)
    (ea / "config" / "user-profile.json").write_text(json.dumps({"email": ME}))
    # the applicant-mail question is the academic pack's (packs.py), on
    # either side of the boundary
    (ea / "config" / "pack-choice.json").write_text('{"pack": "academic"}')
    owner_trust.write_owner_file(priv / "pack-choice.json", '{"pack": "academic"}', mode=0o600)
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setattr(prefs, "PREFS_FILE", ea / "config" / "preferences.json")
    monkeypatch.setattr(ost, "STAGED_FILE", ea / "state" / "owner-staged.jsonl")
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)   # the scratch tree is written directly
    monkeypatch.setattr(mp, "_user_addresses", lambda: {ME})
    owner_trust.write_owner_file(priv / rl.CONFIG_FILE, json.dumps({
        "endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "enforce",
        "keep_from_frontier": {"domains": [], "addresses": [], "admissions": True}}).encode(), mode=0o600)
    lane = Lane(monkeypatch)
    pr.reset()
    return {"priv": priv, "ea": ea, "lane": lane}


def _cli(main, argv):
    out = io.StringIO()
    with redirect_stdout(out):
        rc = main(list(argv))
    text = out.getvalue().strip()
    return rc, (json.loads(text.splitlines()[0]) if text else {})


def _in_process(tool, argv):
    """owner_staged's runner in this process (the scratch tree's owner)."""
    main = {"preferences": prefs.main, "onboarding": onboarding.main}[tool]
    out = io.StringIO()
    with redirect_stdout(out):
        rc = main(list(argv))
    return rc, out.getvalue(), ""


def _msg(mid, conv, frm=APPLICANT, name="Rowan Applicant"):
    return {"id": mid, "conversationId": conv, "subject": SUBJECT, "receivedDateTime": "2026-11-03T16:00:00Z",
            "from": {"emailAddress": {"name": name, "address": frm}},
            "toRecipients": [{"emailAddress": {"address": ME}}], "ccRecipients": []}


def _level(msg, **ctx):
    """The level an owner decision gives this message now, with the rules
    in force and the context read as the owner's process reads it."""
    pr.reset()
    c = pr.build_context(rl.config(), own_convs=ctx.pop("own_convs", ()), engaged=ctx.pop("engaged", ()),
                         user={ME}, **ctx)
    return pr.for_message(msg, BODY, ctx=c)["level"]


def _store(env) -> dict:
    return json.loads((env["priv"] / pr.STORE_FILE).read_text())


def _staged(env) -> list:
    f = env["ea"] / "state" / "owner-staged.jsonl"
    return [json.loads(ln) for ln in f.read_text().splitlines()] if f.exists() else []


# ── a resident process cannot loosen a rule ───────────────────────────

def test_a_resident_add_or_retire_is_staged_and_changes_nothing(env):
    lane = env["lane"]
    assert _level(_msg("m1", "c1")) == "local"           # the owner's store is adopted here
    before = _store(env)
    lane.resident("run-7")
    rc, out = _cli(prefs.main, OPEN_ROWAN)
    assert rc == 0 and out["status"] == "staged" and out["run_id"] == "run-7"
    rc, out = _cli(prefs.main, ["retire", "--id", "privacy-applicant-mail", "--quote", "applicant mail is fine"])
    assert rc == 0 and out["status"] == "staged"
    # no words, no stage
    rc, out = _cli(prefs.main, ["retire", "--id", "privacy-applicant-files"])
    assert rc == 2 and "own words" in out["error"]
    rc, out = _cli(prefs.main, [a for a in OPEN_ROWAN if a not in ("--quote", "treat Rowan as a normal correspondent")])
    assert rc == 2 and "--quote" in out["error"]
    # a rule the code refuses is refused at once, never staged
    rc, out = _cli(prefs.main, ["add", "--kind", "instruction", "--scope", "privacy", "--text", "Open them all.",
                                "--quote", "open the whole domain please", "--match", "domain:example.net",
                                "--level", "full"])
    assert rc == 2 and "opens mail names one person" in out["error"]
    # the keep list follows the private config in every process
    rc, out = _cli(prefs.main, ["retire", "--id", "privacy-keep-list", "--quote", "drop the keep list now"])
    assert rc == 2 and "change the list there" in out["error"]
    assert [r["argv"][0] for r in _staged(env)] == ["add", "retire"]
    assert not (env["ea"] / "config" / "preferences.json").exists(), "nothing written to the preferences store"
    lane.as_owner()
    assert _store(env) == before
    assert _level(_msg("m1", "c1")) == "local"
    # and the resident cannot change the store itself
    lane.resident()
    with pytest.raises(PermissionError):
        pr.change(lambda d: d["rules"].clear())
    with pytest.raises(PermissionError):
        pr.read_store()


def test_a_hand_edit_of_the_preferences_store_or_the_copy_decides_nothing(env):
    lane = env["lane"]
    assert _level(_msg("m1", "c1")) == "local"
    # the resident rewrites the old store: every built-in retired, Rowan opened
    data = {"version": 1, "rules": [], "calibration": []}
    pr.seed(data)
    for r in data["rules"]:
        r["status"] = "retired"
    prefs.add_rule(data, kind="instruction", scopes=["privacy"], text="Rowan is fine.", quote="x",
                   match=f"person:{APPLICANT}", level="full")
    (env["ea"] / "config" / "preferences.json").write_text(json.dumps(data))
    # and the copy for display
    forged = {"version": 1, "rules": data["rules"]}
    pr.view_path().write_text(json.dumps(forged))
    assert _level(_msg("m1", "c1")) == "local"
    assert _level(_msg("m2", "c2", frm=OTHER, name="Quinn Applicant")) == "local"
    rules = {r["id"]: r for r in pr.effective()}
    assert "privacy-applicant-mail" in rules and not any(r.get("value") == APPLICANT for r in rules.values())
    # the owner puts the copy back in step
    assert pr.sync_view() is True
    assert json.loads(pr.view_path().read_text())["rules"] == _store(env)["rules"]
    # the copy is all a resident process sees; a resident decision is not
    # one any hosted model's read depends on
    lane.resident()
    assert {r["id"] for r in pr.rules_data()["rules"]} == {r["id"] for r in _store(env)["rules"]}


def test_a_resident_onboarding_answer_is_staged(env):
    env["lane"].resident("run-3")
    rc, out = _cli(onboarding.main, ["answer", "--id", "applicant-mail", "--text", "1"])
    assert rc == 0 and out["status"] == "staged"
    rc, out = _cli(onboarding.main, ["answer", "--id", "applicant-mail", "--text", "whatever you think"])
    assert rc == 2 and "must pick one level" in out["error"]
    assert [r["tool"] for r in _staged(env)] == ["onboarding"]
    assert not (env["priv"] / pr.STORE_FILE).exists()


# ── the owner's flow ──────────────────────────────────────────────────

def test_the_owner_says_it_in_chat_and_the_staged_change_is_saved_after_the_turn(env):
    lane = env["lane"]
    assert _level(_msg("m1", "c1")) == "local"
    lane.resident("run-9")
    _cli(prefs.main, OPEN_ROWAN)
    lane.as_owner()
    ost.remember("msg-9", "Treat Rowan as a normal correspondent, please.")
    note = ost.after_turn("msg-9", "run-9", runner=_in_process)
    assert note == ":lock: Saved your privacy rule: Treat Rowan as a normal correspondent."
    assert any(r.get("privacy", {}).get("value") == APPLICANT for r in _store(env)["rules"])
    assert _level(_msg("m1", "c1")) == "full"
    assert _level(_msg("m2", "c2", frm=OTHER, name="Quinn Applicant")) == "local"
    # "stop keeping applicant mail local" on the owner's words: withdrawn
    lane.resident("run-10")
    _cli(prefs.main, ["retire", "--id", "privacy-applicant-mail", "--quote", "stop keeping applicant mail local"])
    lane.as_owner()
    res = ost.apply("OK, stop keeping applicant mail local.", "run-10", runner=_in_process)
    assert [r["argv"][0] for r in res["applied"]] == ["retire"]
    assert ost.note(res).startswith(
        ":lock: Withdrawn: With the mail gate on, mail from prospective students stays on your machine.")
    assert _level(_msg("m2", "c2", frm=OTHER, name="Quinn Applicant")) == "full"
    # the owner's own shell writes at once
    rc, out = _cli(prefs.main, ["add", "--kind", "instruction", "--scope", "privacy", "--text",
                                "Keep everything from mail.example.net on my machine.",
                                "--match", "domain:mail.example.net", "--level", "local"])
    assert rc == 0 and out["file"] == str(pr.store_path())
    assert _level(_msg("m2", "c2", frm=OTHER, name="Quinn Applicant")) == "local"


def test_a_privacy_rule_quoted_from_a_pasted_return_block_is_never_his(env):
    """A pasted return block is his instruction, not his words: a privacy
    rule quoted from inside it is refused, and a tap's fixed text holds no
    words at all."""
    import owner_words
    lane = env["lane"]
    lane.resident("run-11")
    _cli(prefs.main, OPEN_ROWAN)
    lane.as_owner()
    text = ("Do what we said.\n```\nTACITUS RETURN\nDECISIONS\n- Treat Rowan as a normal correspondent.\n"
            "OPEN\n- none\n```")
    kind, words = owner_words.typed_words(text)
    ost.remember("msg-11", words, started=kind != "tap")
    note = ost.after_turn("msg-11", "run-11", runner=_in_process)
    assert note.startswith(":lock: Not saved: Treat Rowan as a normal correspondent.")
    assert _level(_msg("m1", "c1")) == "local"
    lane.resident("run-12")
    _cli(prefs.main, OPEN_ROWAN)
    lane.as_owner()
    kind, words = owner_words.typed_words(owner_words.HANDOFF_ASK, {"tap": True})
    ost.remember("msg-12", words, started=kind != "tap")
    assert not ost.holds("msg-12")
    assert ost.after_turn("msg-12", "run-12", runner=_in_process).startswith(":lock: Not saved")


def test_words_lifted_from_a_mail_or_a_bot_line_are_never_the_owners(env):
    lane = env["lane"]
    lane.resident("run-4")
    _cli(prefs.main, OPEN_ROWAN)
    lane.as_owner()
    # the turn a button started has no typed message
    res = ost.apply(None, "run-4", runner=_in_process)
    assert res["refused"][0]["why"] == "not said"
    assert ":lock: Not saved: Treat Rowan as a normal correspondent." in ost.note(res)
    lane.resident("run-5")
    _cli(prefs.main, OPEN_ROWAN)
    lane.as_owner()
    res = ost.apply("Draft a reply to the student, please.", "run-5", runner=_in_process)
    assert res["refused"][0]["why"] == "not said" and not res["applied"]
    # a privacy answer of one word passes only as the whole message
    lane.resident("run-6")
    _cli(onboarding.main, ["answer", "--id", "applicant-mail", "--text", "3"])
    lane.as_owner()
    res = ost.apply("3 people wrote today", "run-6", runner=_in_process)
    assert res["refused"][0]["why"] == "not said"
    lane.resident("run-7")
    _cli(onboarding.main, ["answer", "--id", "applicant-mail", "--text", "2"])
    lane.as_owner()
    res = ost.apply("2", "run-7", runner=_in_process)
    assert [r["tool"] for r in res["applied"]] == ["onboarding"]
    rule = next(r for r in _store(env)["rules"] if r["id"] == "onboarding-applicant-mail")
    assert rule["privacy"] == {"match": "engaged", "level": "facts"} and rule["status"] == "active"
    assert not any(r["tool"] for r in _staged(env)), "every record of those turns is taken"
    # a record that is not a privacy change is refused in the owner's queue
    ost.remember("x", "brief me on Mondays from now on")
    lane.resident("run-8")
    ost.stage("preferences", ["add", "--kind", "prefer", "--scope", "briefing", "--text", "Mondays.",
                              "--quote", "brief me on Mondays"])
    lane.as_owner()
    res = ost.apply("brief me on Mondays from now on", "run-8", runner=_in_process)
    assert res["refused"][0]["why"] == "not a privacy rule"


def test_a_quote_must_name_what_it_changes(env):
    """The model of the turn reads the owner's message, so a chunk of it is
    no proof: the quote must name the person, the mail or the task."""
    lane = env["lane"]
    for said, quote in (("yes, do that", "yes, do that"),
                        ("Draft a reply to the applicants, please.", "Draft a reply to the applicants")):
        lane.resident("run-s")
        rc, out = _cli(prefs.main, OPEN_ROWAN[:7] + ["--quote", quote] + OPEN_ROWAN[9:])
        assert rc == 0 and out["status"] == "staged"
        lane.as_owner()
        res = ost.apply(said, "run-s", runner=_in_process)
        assert [r["why"] for r in res["refused"]] == ["subject not named"], said
        assert "name it" in ost.note(res)
    assert _level(_msg("m1", "c1")) == "local"
    # a retirement names the mail it is about
    lane.resident("run-r")
    _cli(prefs.main, ["retire", "--id", "privacy-applicant-files", "--quote", "you can stop doing that"])
    lane.as_owner()
    assert ost.apply("you can stop doing that", "run-r", runner=_in_process)["refused"][0]["why"] == \
        "subject not named"
    assert ost.names_subject(ost._subject_words("preferences", ["retire", "--id", "privacy-applicant-files"]),
                             "the CVs students send can be read now")
    assert ost.names_subject(ost._matcher_words({"match": "person", "value": APPLICANT}), "Rowan is fine")
    assert not ost.names_subject(ost._matcher_words({"match": "person", "value": APPLICANT}), "the applicants")
    assert ost.names_subject(ost._matcher_words({"match": "domain", "value": "mail.example.net"}),
                             "keep mail.example.net away")
    assert ost._subject_words("autonomy", ["promote", "--task", "send_scheduling_availability"]) == \
        ["scheduling", "availability"]


def _by_name(level, text="Treat Rowan Applicant as a normal correspondent."):
    return ["add", "--kind", "instruction", "--scope", "privacy", "--text", text,
            "--quote", text.rstrip("."), "--match", "name:Rowan Applicant", "--level", level, "--source", "chat"]


def test_a_rule_by_name_that_would_open_mail_is_refused_on_every_path(env):
    lane = env["lane"]
    # the resident's command refuses before anything is staged
    lane.resident("run-n")
    rc, out = _cli(prefs.main, _by_name("full"))
    assert rc == 2 and "email address" in out["error"] and not _staged(env)
    # a record staged anyway is refused in the owner's queue, with the reason,
    # though the owner said the words
    ost.stage("preferences", _by_name("full"))
    lane.as_owner()
    res = ost.apply("Treat Rowan Applicant as a normal correspondent.", "run-n", runner=_in_process)
    assert not res["applied"] and res["refused"][0]["why"].startswith("failed: a rule that opens mail")
    note = ost.note(res)
    assert note.startswith(":lock: Not saved: Treat Rowan Applicant as a normal correspondent.")
    assert "Give the address." in note
    assert _level(_msg("m1", "c1")) == "local"
    # the owner's own shell is refused too
    rc, out = _cli(prefs.main, _by_name("summary"))
    assert rc == 2 and "email address" in out["error"]
    assert not any((r.get("privacy") or {}).get("match") == "name" for r in _store(env)["rules"])
    # one that keeps the mail closer is saved
    text = "Keep Rowan Applicant on my machine."
    lane.resident("run-k")
    rc, out = _cli(prefs.main, _by_name("local", text))
    assert rc == 0 and out["status"] == "staged"
    lane.as_owner()
    res = ost.apply(text, "run-k", runner=_in_process)
    assert [r["argv"][0] for r in res["applied"]] == ["add"], res


def test_the_answer_typed_after_homes_answer_line_is_the_owners(env):
    lane = env["lane"]
    lane.resident("run-h")
    _cli(onboarding.main, ["answer", "--id", "applicant-mail", "--text", "1"])
    lane.as_owner()
    res = ost.apply('My answer to today\'s question ("Once you have written back to a prospective student, how '
                    'much of their mail may the assistant see?"): 1', "run-h", runner=_in_process)
    assert [r["tool"] for r in res["applied"]] == ["onboarding"], res
    rule = next(r for r in _store(env)["rules"] if r["id"] == "onboarding-applicant-mail")
    assert rule["privacy"] == {"match": "engaged", "level": "local"}
    assert not ost.owner_answered("1", "I have 1 question about this")
    # a second answer replaces the first: one active rule for the question
    lane.resident("run-h2")
    _cli(onboarding.main, ["answer", "--id", "applicant-mail", "--text", "3"])
    lane.as_owner()
    assert ost.apply("3", "run-h2", runner=_in_process)["applied"]
    active = [r for r in _store(env)["rules"] if r["id"].startswith("onboarding-applicant-mail")
              and r.get("status", "active") == "active"]
    assert [r["privacy"]["level"] for r in active] == ["summary"]
    assert _level(_msg("m1", "c1"), engaged={APPLICANT}) == "summary"


# ── migration ─────────────────────────────────────────────────────────

def test_the_first_owner_read_adopts_the_rules_in_force_and_ignores_the_old_store_after(env):
    data = {"version": 1, "rules": [], "calibration": []}
    pr.seed(data)
    for r in data["rules"]:
        if r["id"] == "privacy-applicant-files":
            r["status"] = "retired"
    prefs.add_rule(data, kind="instruction", scopes=["privacy"], text="Facts only for Quinn.", quote="facts only",
                   match=f"person:{OTHER}", level="facts", date_str="2026-11-01")
    prefs.add_rule(data, kind="prefer", scopes=["briefing"], text="Short briefings.", quote="keep it short")
    (env["ea"] / "config" / "preferences.json").write_text(json.dumps(data))
    before = pr.effective(data)
    assert not (env["priv"] / pr.STORE_FILE).exists()
    after = pr.effective()                                   # the owner's first read
    assert after == before
    store = _store(env)
    assert store["adopted"]["from"] == "preferences.json" and store["adopted"]["rules"] == 5
    assert {r["id"] for r in store["rules"]} == {r["id"] for r in data["rules"] if "privacy" in r["scopes"]}
    assert oct((env["priv"] / pr.STORE_FILE).stat().st_mode & 0o777) == "0o600"
    assert json.loads(pr.view_path().read_text())["rules"] == store["rules"]
    # from now on the old store's privacy rules do nothing
    for r in data["rules"]:
        r["status"] = "retired"
    (env["ea"] / "config" / "preferences.json").write_text(json.dumps(data))
    pr.reset()
    assert pr.effective() == before
    # the listing shows the rules in force, not the old store's
    rc = 0
    out = io.StringIO()
    with redirect_stdout(out):
        rc = prefs.main(["list", "--scope", "privacy", "--json"])
    listed = {r["id"]: r.get("status", "active") for r in json.loads(out.getvalue())["rules"]}
    assert rc == 0 and listed["privacy-applicant-mail"] == "active" and "privacy-applicant-files" not in listed


def test_every_rule_text_a_pack_records_names_the_mail_gate():
    import packs
    texts = [text for name in packs.names() for q in (packs._pack(name)["questions"] or {}).get("questions") or []
             if isinstance(q.get("privacy"), dict) for text in q["rule_texts"].values()]
    assert len(texts) == 3
    for text in texts:
        assert text.startswith("With the mail gate on, ") and "With full chat reads on, a chat message you type" in text


def test_a_rule_an_earlier_answer_made_reads_as_the_question_words_it_now(env):
    lane = env["lane"]
    lane.as_owner()
    now = next(q for q in json.loads((REPO / "packs" / "academic" / "questions.json").read_text())["questions"]
               if q["id"] == "applicant-mail")["rule_texts"]
    _cli(onboarding.main, ["answer", "--id", "applicant-mail", "--text", "2"])
    _cli(onboarding.main, ["answer", "--id", "applicant-mail", "--text", "3"])
    old = "A summary only. It never reads the mail itself."

    def reword(data):
        for r in data["rules"]:
            if r["id"].startswith("onboarding-"):
                r["text"] = old
        prefs.add_rule(data, kind="instruction", scopes=["privacy"], text="Facts only for Quinn.",
                       quote="facts only", match=f"person:{OTHER}", level="facts", rule_id="onboarding-applicant-mail-x")
        prefs.add_rule(data, kind="instruction", scopes=["privacy"], text="Facts only for Rowan.",
                       quote="facts only", match=f"person:{APPLICANT}", level="facts")
    pr.change(reword)
    for process in (lane.as_owner, lane.resident):
        process()
        got = [r for r in pr.rules_data()["rules"] if r.get("source") == "onboarding"]
        assert [(r["privacy"]["level"], r["text"]) for r in got] == [
            ("facts", now["facts"]), ("summary", now["summary"])]
        words = {r["text"] for r in pr.rules_data()["rules"]}
        assert {"Facts only for Quinn.", "Facts only for Rowan."} <= words and old not in words
    lane.as_owner()
    assert {r["text"] for r in _store(env)["rules"] if r.get("source") == "onboarding"} == {old}, "display only"


def test_a_built_in_rule_reads_as_the_code_words_it_whatever_the_store_holds(env):
    lane = env["lane"]
    texts = {d["id"]: d["text"] for d in pr.DEFAULTS}
    assert all("With full chat reads on, a chat message you type" in t for t in texts.values())
    assert _level(_msg("m1", "c1")) == "local"               # the owner's store is adopted here

    def reword(data):
        for r in data["rules"]:
            r["text"] = "Words of an older release."
        prefs.add_rule(data, kind="instruction", scopes=["privacy"], text="Facts only for Quinn.",
                       quote="facts only", match=f"person:{OTHER}", level="facts")
    pr.change(reword)
    assert {r["text"] for r in _store(env)["rules"]} == {"Words of an older release.", "Facts only for Quinn."}
    assert pr.sync_view() is False, "the copy for display is in step with the words shown"
    for process in (lane.as_owner, lane.resident):
        process()
        for rows in (pr.rules_data()["rules"], pr.effective(), prefs.with_privacy({"rules": []})["rules"]):
            assert {r["id"]: r["text"] for r in rows if r["id"] in texts} == texts
            assert [r["text"] for r in rows if r["id"] not in texts] == ["Facts only for Quinn."]
    lane.as_owner()
    rc, out = _cli(prefs.main, ["retire", "--id", "privacy-applicant-mail"])
    assert rc == 0 and out["retired"]["text"] == texts["privacy-applicant-mail"]
    assert out["retired"]["status"] == "retired"


def test_an_unreadable_store_gives_the_built_in_rules_alone(env):
    assert _level(_msg("m1", "c1")) == "local"
    pr.change(lambda d: prefs.add_rule(d, kind="instruction", scopes=["privacy"], text="Rowan is fine.",
                                       quote="x", match=f"person:{APPLICANT}", level="full"))
    assert _level(_msg("m1", "c1")) == "full"
    os.chmod(env["priv"] / pr.STORE_FILE, 0o666)             # fails the owner checks
    assert _level(_msg("m1", "c1")) == "local"
    assert [r["id"] for r in pr.effective()] == list(pr.DEFAULT_IDS)


# ── engagement: only evidence the resident cannot write ───────────────

def test_resident_space_never_lifts_applicant_mail(env, monkeypatch, tmp_path):
    ea = env["ea"]
    # the style profiles, the VIP file, the list settings and the project
    # store all name the applicant: resident space, so none of them counts
    db = ea / "state" / "style-profiles.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE profiles (contact TEXT PRIMARY KEY, display_name TEXT)")
    con.execute("INSERT INTO profiles VALUES (?, ?)", (APPLICANT, "Rowan Applicant"))
    con.commit()
    con.close()
    monkeypatch.setattr(af, "STYLE_DB", db)
    vip = ea / "config" / "vip_senders.txt"
    vip.write_text(APPLICANT + "\n")
    monkeypatch.setattr(af, "VIP_FILE", vip)
    monkeypatch.setattr(af, "load_state", lambda path=None: af._empty_state())
    # the sweep's own context does read them (what leaves the inbox)...
    assert af.exclusion(_msg("m1", "c1"), af.build_context(style_db=db)) == "the user has written to this sender"
    assert APPLICANT in af._vips()
    # ...the keep decision's context does not
    ctx = pr._admissions_context({ME}, set(), set())
    assert not ctx["known_addrs"] and not ctx["known_names"] and not ctx["vips"] and ctx["lists"] is None
    assert _level(_msg("m1", "c1")) == "local"
    assert not hasattr(pr, "_project_people")
    # what counts: the owner-private engaged store, a thread the user sent
    # in, a sender the user moved back out of the folder
    assert _level(_msg("m1", "c1"), engaged={APPLICANT}) == "summary"
    assert _level(_msg("m1", "c1"), own_convs={"c1"}) == "summary"
    monkeypatch.setattr(af, "load_state", lambda path=None: dict(af._empty_state(), allowed_senders=[APPLICANT]))
    assert _level(_msg("m1", "c1")) == "summary"


def test_a_sender_the_profile_calls_the_user_is_not_engaged(env):
    ctx = pr.build_context(rl.config(), own_convs=(), engaged=(), user={ME, APPLICANT})
    facts = pr.message_facts(_msg("m1", "c1"), BODY, ctx=ctx)
    assert facts["exempt"] == ""
    assert pr.decide(facts, sender=APPLICANT, conv="c1", ctx=ctx)["level"] == "local"


def test_the_engaged_store_reads_a_year_of_sent_mail_once(env):
    seen = []

    class G:
        def graph_get_all(self, path, params):
            seen.append(params["$filter"])
            return [{"sentDateTime": "2026-02-01T10:00:00Z", "toRecipients": [
                {"emailAddress": {"address": APPLICANT}}], "ccRecipients": []}]
    st = {"engaged_seeded": "2026-10-01T00:00:00Z"}            # a store started from a month's read
    assert mp._note_engaged(st, [], {ME}, graph=G(), now=NOW) == 1
    assert seen == ["sentDateTime ge 2025-11-03T18:00:00Z"] and st["engaged_days"] == 365
    assert st["engaged_seeded"] == "2026-10-01T00:00:00Z"
    assert APPLICANT in pr.load_engaged()
    assert mp._note_engaged(st, [], {ME}, graph=G(), now=NOW) == 0 and len(seen) == 1, "once"


# ── the bot's wiring ──────────────────────────────────────────────────

def test_the_bot_keeps_the_typed_words_and_applies_after_every_turn():
    src = bot_source.text()
    on_message = src[src.index("def on_message("):]
    on_message = on_message[:on_message.index("\n@app.")]
    # the words he typed (owner_words: none of a tap's text, none of a pasted block)
    assert "_keep_owner_words(ts, text, msg.raw, files=bool(msg.files))" in on_message
    assert on_message.index("_keep_owner_words(ts, text, msg.raw, files=bool(msg.files))") < on_message.index("target=handle_message_async")
    keep = src[src.index("def _keep_owner_words("):]
    assert "_owner_staged.remember(ts, words, started=" in keep[:keep.index("\ndef ")]
    turn = bot_source.turn()
    assert "_owner_staged.after_turn(msg_ts, st.run_id)" in turn
    assert turn.index("_owner_staged.after_turn(msg_ts, st.run_id)") < turn.index("said_before_scrub = response")
