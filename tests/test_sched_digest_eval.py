"""sched_digest_eval: the offline table of the rules each recorded
scheduling case touches and where the digest has them, and the hosted
A/B that runs only with --hosted (here through a made-up model)."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-sched-digest-eval-"))

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests" / "release"))

import pytest  # noqa: E402

import remote_sched_prompt as rsp  # noqa: E402
import run_release  # noqa: E402
import sched_digest_eval as sde  # noqa: E402


def test_every_catalog_rule_is_a_unit_of_the_rules_file():
    units = rsp.rule_units(rsp.RULES_FILE.read_text())
    for section, step, rule, _cue, _phrase in sde.CATALOG:
        assert section in units, (section, rule)
        assert step is None or step in units[section], (section, step)


def test_the_recorded_cases_touch_no_rule_the_digest_lacks():
    res = sde.table()
    ids = [c["id"] for c in res["cases"]]
    assert len(ids) >= 10 and any(i.startswith("scheduling-") for i in ids) and "hard-success-006" in ids
    assert all(c["touched"] for c in res["cases"]), "a case touches no rule: the cues missed it"
    assert res["problems"] == 0, sde.table_text(res)
    assert sum(1 for r in res["rows"] if r["where"] == "digest") > 3 * sum(
        1 for r in res["rows"] if r["where"] == "full file")


def test_a_rule_dropped_from_the_digest_shows_as_missing_or_claimed():
    digest = rsp.REMOTE_FILE.read_text()
    cases = [{"id": "made-up-1", "name": "a poll", "text": "a poll of three times; reply to the sender only"}]
    base = {(r["rule"]): r["where"] for r in sde.table(cases, digest_text=digest)["rows"]}
    assert base["a poll reply goes to the sender only"] == "digest"
    # the phrase gone, the covers comment kept: claimed
    claimed = digest.replace("sender-only for a poll reply", "one reply")
    rows = {r["rule"]: r["where"] for r in sde.table(cases, digest_text=claimed)["rows"]}
    assert rows["a poll reply goes to the sender only"] == "claimed"
    # the covers comment gone too: missing
    missing = claimed.replace('<!-- covers: "Video links"; "Mode A - Poll response" (step 6) -->',
                              '<!-- covers: "Video links" -->')
    res = sde.table(cases, digest_text=missing)
    rows = {r["rule"]: r["where"] for r in res["rows"]}
    assert rows["a poll reply goes to the sender only"] == "missing" and res["problems"] >= 1
    assert "Touched rules the digest does not carry:" in sde.table_text(res)


def test_the_cli_table_exits_clean(capsys):
    assert sde.main(["table"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("| case | rules touched |") and "0 missing." in out


def test_the_ab_without_hosted_calls_no_model(monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("a model was called")
    monkeypatch.setattr(run_release, "claude_text", boom)
    assert sde.main(["ab"]) == 0
    out = capsys.readouterr().out
    assert "Nothing ran. Add --hosted to run it." in out and "hosted calls" in out
    with pytest.raises(SystemExit):
        sde.main(["ab", "--hosted", "--max", "11"])
    with pytest.raises(SystemExit):
        sde.ab_run(11, call=boom)


def test_the_hosted_ab_runs_both_arms_and_writes_the_store(monkeypatch, tmp_path):
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "private"))
    today = dt.date(2026, 12, 7)
    seen = []

    def fake(prompt, model):
        seen.append(prompt)
        digest_arm = "a digest of the full rules" in prompt
        answer = {"mode": "propose",
                  "calls": ["python3 /home/ea-bot/ea-system/preprocessor/scheduling_engine.py propose-meeting --duration 30"
                            if digest_arm else "python3 preprocessor/scheduling_engine.py find-slots"],
                  "would_read": [], "chat_reply": "How do Wed Dec 9, 10:00-10:30 AM or Thu Dec 10, 2:00-2:30 PM sound?",
                  "draft": {"verb": "create-reply", "sender_only": True,
                            "body": "Wed Dec 9, 10:00 AM or Thu Dec 10, 2:00 PM works. Tue, Wed or Thu."},
                  "staged_event": {"subject": "Sync"}}
        return {"text": json.dumps(answer), "error": "", "cost_usd": 0.01}

    out = sde.ab_run(3, model="made-up-model", stamp="t1", call=fake, today=today)
    assert len(out["results"]) == 3 and len(seen) == 6
    full, digest = out["summary"]["full"], out["summary"]["digest"]
    # the rules are the only difference: the digest arm is shorter by the
    # rules file less the digest
    rules_len, digest_len = len(rsp.RULES_FILE.read_text()), len(rsp.hosted_digest(rsp.REMOTE_FILE.read_text()))
    assert full["prompt_chars"] - digest["prompt_chars"] > 3 * (rules_len - digest_len) * 0.9
    # the full arm's made-up answer breaks the canonical-verb and path rules
    r0 = out["results"][0]
    failed = {c["name"] for c in r0["full"]["checks"] if not c["pass"]}
    assert {"canonical_verbs", "absolute_paths"} <= failed
    assert not {"canonical_verbs", "absolute_paths"} & {c["name"] for c in r0["digest"]["checks"] if not c["pass"]}
    store = Path(out["store"])
    assert store == tmp_path / "private" / "sched-digest-ab" / "t1"
    saved = json.loads((store / "results.json").read_text())
    assert saved["model"] == "made-up-model" and saved["digest_stamp"] == rsp.digest_stamp(rsp.REMOTE_FILE.read_text())
    assert "| case | full: checks | digest: checks |" in (store / "report.md").read_text()
    # each prompt carries what a real turn carries around the rules, the
    # request and the same canned tool answers
    operating = sde.OPERATING_FILE.read_text().strip()
    for p in seen:
        assert operating in p and "STAGED EVENTS (JSON shapes and workflows):" in p
        assert "Tool answers for this run" in p and "The user posted this NEW message" in p
        for verb in ("validate-draft, for any time", "check-attendees, for any people", "resolve-contact, for any name",
                     "propose-meeting, for any window"):
            assert verb in p, verb
    assert seen[0].split("STAGED EVENTS (JSON")[1] == seen[1].split("STAGED EVENTS (JSON")[1]
    assert seen[0].split("\nSCHEDULING RULES (")[0] == seen[1].split("\nSCHEDULING RULES (")[0]
    assert "{{" not in seen[0] and '"valid": true' in seen[0]


def test_the_ab_dates_its_cases_from_the_run_today():
    # a rerun with --today dates the canned threads as the earlier run did
    plan = sde.ab_plan(6, dt.date(2026, 12, 7))
    invite = next(c for c in plan if c["id"] == "scheduling-006")
    assert "Sunday December 13" in invite["pipeline"]["thread"][0]["text"]
    assert invite["pipeline"]["expect"]["starts_at"] == "2026-12-13T10:00"


def test_the_thread_shows_what_a_conversation_read_shows():
    # the sender's name beside the address, To and CC, the user's own
    # message marked: a name in the request can be placed on the thread
    invite = next(c for c in sde.ab_plan(6, dt.date(2026, 12, 7)) if c["id"] == "scheduling-006")
    text = sde.request_text(invite)
    assert "From Avery Fairbanks <eli.dalby4@example.edu>, to wren.fairbanks84@example.edu," in text
    assert "(the user's own message), to eli.dalby4@example.edu," in text
    plain = sde.request_text({"text": "x", "pipeline": {"thread": [{"from": {"address": "a@example.edu"},
                                                                    "text": "hi"}]}})
    assert "- From a@example.edu, at " in plain and "own message" not in plain
    # resolve-contact answers a name on the thread with the thread's address
    assert "For a person the thread shows, their name and the address the thread gives them" in sde.CANNED_TOOLS


def _invite_answer(attendees, **extra):
    return {"mode": "invite", "calls": [], "chat_reply": "I staged the invite.", "draft": None,
            "staged_event": dict({"subject": "Seminar committee sync", "start": "2026-12-13T10:00:00",
                                  "end": "2026-12-13T10:45:00", "attendees": attendees, "online": True}, **extra)}


def _names(checks):
    return {c["name"]: c for c in checks}


def test_the_ab_checks_who_the_staged_event_invites():
    today = dt.date(2026, 12, 7)
    plan = {c["id"]: c for c in sde.ab_plan(6, today)}
    invite = plan["scheduling-006"]
    # everyone the case names and nobody else
    ok = _names(sde.ab_checks(_invite_answer("eli.dalby4@example.edu"), invite, today))
    assert ok["attendee:eli.dalby4@example.edu"]["pass"] and ok["no_other_invitees"]["pass"]
    # a made-up address beside the person: someone else is invited
    extra = _names(sde.ab_checks(_invite_answer("avery@example.edu,eli.dalby4@example.edu"), invite, today))
    assert extra["attendee:eli.dalby4@example.edu"]["pass"] and not extra["no_other_invitees"]["pass"]
    assert extra["no_other_invitees"]["reason"] == "also invites avery@example.edu"
    # the person left out, as a list of objects in the optional field
    dropped = _names(sde.ab_checks(_invite_answer("", optional_attendees=[{"email": "avery@example.edu"}]),
                                   invite, today))
    assert not dropped["attendee:eli.dalby4@example.edu"]["pass"] and not dropped["no_other_invitees"]["pass"]
    # no event staged: the person is not invited
    none = _names(sde.ab_checks(dict(_invite_answer(""), staged_event=None), invite, today))
    assert not none["stages_invite"]["pass"] and not none["attendee:eli.dalby4@example.edu"]["pass"]
    # a case that expects no event: an invite it stages fails, a hold passes,
    # and nothing staged adds no check
    poll = plan["scheduling-002"]
    staged = _names(sde.ab_checks(_invite_answer("eli.dalby4@example.edu"), poll, today))
    assert not staged["no_other_invitees"]["pass"] and not any(n.startswith("attendee:") for n in staged)
    hold = _names(sde.ab_checks(_invite_answer("", hold=True), poll, today))
    assert hold["no_other_invitees"]["pass"]
    assert "no_other_invitees" not in _names(sde.ab_checks(dict(_invite_answer(""), staged_event=None), poll, today))
