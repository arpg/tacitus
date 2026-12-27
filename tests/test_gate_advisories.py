"""scripts/dev/gate_advisories.py: the daily check of the Graph gate's Mac
packages for known advisories. Every package, id and version is made up, and
nothing here asks the network."""
from __future__ import annotations

import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "dev"))

import gate_advisories as ga  # noqa: E402

TODAY = date(2030, 1, 10)
HASH = " --hash=sha256:" + "0" * 64
PACKAGES = f"Made_Up.client==1.2.3{HASH}\nmade-up-helper==0.4.0{HASH}\n"
WORKFLOW = ROOT / ".github" / "workflows" / "gate-advisories.yml"


def _record(id_, *aliases, name="made-up-client", events=({"introduced": "0"}, {"fixed": "1.3.0"}), **more):
    return {"id": id_, "aliases": list(aliases),
            "affected": [{"package": {"name": name}, "ranges": [
                {"type": "GIT", "events": [{"introduced": "0"}, {"fixed": "9c52aa"}]},
                {"type": "ECOSYSTEM", "events": list(events)}]}], **more}


def _ask(records=(), requires=">=3.9", known=True):
    """A stand-in for the two services."""
    def ask(url, body=None):
        if url != ga.OSV:
            if requires is None:
                raise ga.CannotAsk("no answer")
            return requires if isinstance(requires, dict) else {"info": {"requires_python": requires}}
        name = body["package"]["name"]
        if name == ga.KNOWN_BAD[0]:
            return {"vulns": [_record("GHSA-known", name=name)]} if known else {}
        return {"vulns": list(records)} if name == "made-up-client" else {}
    return ask


def _check(records=(), judged="", **kw):
    return ga.check(PACKAGES, judged, "3.9", TODAY, _ask(records, **kw))


def test_no_advisory_is_a_clean_answer():
    assert _check() == []


@pytest.mark.parametrize("turn", [1, -1])
def test_one_advisory_in_two_databases_is_one_line_with_the_later_fix(turn):
    records = [_record("PYSEC-2029-7", "CVE-2029-1"),
               _record("GHSA-aaaa-bbbb-cccc", "CVE-2029-1", events=({"introduced": "0"}, {"fixed": "1.10.0"}))]
    found = _check(records[::turn])
    assert [(f["name"], f["version"], f["id"], f["fixed"], f["supported"]) for f in found] == [
        ("Made_Up.client", "1.2.3", "GHSA-aaaa-bbbb-cccc", "1.10.0", True)]
    assert _check(records[::turn], "PYSEC-2029-7 2030-01-11 the gate has no proxy") == []


def test_a_withdrawn_advisory_is_left_out():
    assert _check([_record("GHSA-aaaa", withdrawn="2029-01-01T00:00:00Z")]) == []


def test_the_fix_is_the_nearest_one_above_the_pin():
    events = ({"introduced": "0"}, {"fixed": "1.1.9"}, {"introduced": "1.2.0"}, {"fixed": "1.10.0"},
              {"introduced": "2.0.0"}, {"fixed": "2.0.4"})
    assert _check([_record("GHSA-aaaa", events=events)])[0]["fixed"] == "1.10.0"


@pytest.mark.parametrize("requires, says", [
    (">=3.9", "which supports Python 3.9."),
    (">=3.9,!=3.9.0,!=3.9.1", "which supports Python 3.9."),
    (">=3.10", "which does not support Python 3.9."),
    ({"info": {"requires_python": None}}, "which supports Python 3.9."),
    (None, "did not say whether that version supports Python 3.9."),
    ({}, "did not say whether that version supports Python 3.9."),
])
def test_the_line_says_whether_the_fix_supports_the_gates_python(requires, says):
    line = ga.line(_check([_record("GHSA-aaaa")], requires=requires)[0], "3.9")
    assert "Made_Up.client 1.2.3" in line and "GHSA-aaaa" in line and "1.3.0" in line and line.endswith(says)


def test_an_advisory_without_a_fix_says_so():
    found = _check([_record("GHSA-aaaa", events=({"introduced": "0"}, {"last_affected": "1.2.3"}))])
    assert ga.line(found[0], "3.9").endswith("The check found no version that fixes it.")


@pytest.mark.parametrize("id_", ["GHSA-aaaa", "CVE-2029-1"])
def test_a_judged_advisory_is_left_out_until_its_date(id_):
    records = [_record("GHSA-aaaa", "CVE-2029-1"), _record("GHSA-dddd")]
    assert [f["id"] for f in _check(records, f"# a note\n{id_} 2030-01-11 the gate has no proxy\n")] == ["GHSA-dddd"]
    back = _check(records, f"{id_} 2030-01-10 the gate has no proxy\n")
    assert [(f["id"], f["again"]) for f in back] == [("GHSA-aaaa", True), ("GHSA-dddd", False)]
    assert "Judged before" in ga.line(back[0], "3.9")


@pytest.mark.parametrize("line", ["GHSA-aaaa", "GHSA-aaaa 2030-02-01", "GHSA-aaaa soon no proxy"])
def test_a_judged_line_that_does_not_read_stops_the_check(line):
    with pytest.raises(ga.CannotAsk):
        _check(judged=line)


def test_a_database_that_does_not_know_the_known_one_does_not_count():
    with pytest.raises(ga.CannotAsk):
        _check(known=False)


def test_an_answer_that_is_not_a_list_of_advisories_does_not_count():
    def ask(url, body):
        return {"code": 13, "message": "internal"}
    with pytest.raises(ga.CannotAsk):
        ga.advisories("made-up-client", "1.2.3", ask)


def test_an_empty_package_list_does_not_count():
    with pytest.raises(ga.CannotAsk):
        ga.check("# nothing\n", "", "3.9", TODAY, _ask())


def test_every_page_of_an_answer_is_read():
    def ask(url, body):
        if "page_token" in body:
            assert body["page_token"] == "2"
            return {"vulns": [_record("GHSA-bbbb")]}
        return {"vulns": [_record("GHSA-aaaa")], "next_page_token": "2"}
    assert [min(a["ids"]) for a in ga.advisories("made-up-client", "1.2.3", ask)] == ["GHSA-aaaa", "GHSA-bbbb"]


def test_a_service_that_does_not_answer_is_tried_again_then_an_error(monkeypatch):
    tries = []

    def down(*a, **kw):
        tries.append(1)
        raise OSError("down")
    monkeypatch.setattr(ga.urllib.request, "urlopen", down)
    monkeypatch.setattr(ga.time, "sleep", lambda s: None)
    with pytest.raises(ga.CannotAsk):
        ga.fetch(ga.OSV, {})
    assert len(tries) == 3


# -- the exit codes --------------------------------------------------------------
def test_the_real_files_read_and_the_exit_code_says_what_happened(monkeypatch, capsys):
    """The shipped package list, judged file and Python version parse here, so
    a pull request that breaks one of them fails."""
    if not (ROOT / ga.JUDGED).exists():
        pytest.skip("this copy of the repository has no developer files")
    asked = []

    def ask(url, body=None):
        asked.append(body["package"]["name"])
        return {"vulns": [_record("GHSA-aaaa", name="requests")]} if body["version"] == ga.KNOWN_BAD[1] else {}
    real = ga.check
    monkeypatch.setattr(ga, "check", lambda *a: real(*a, ask=ask))
    told = []
    monkeypatch.setattr(ga, "keep_issue", lambda repo, something, now: told.append(something) or "No issue is open.")
    assert ga.main(["--issue", "made/up"]) == 0
    assert told == [False]
    assert {"msal", "pyjwt", "cryptography"} <= set(asked)


def test_a_person_who_runs_it_sees_everything(monkeypatch, capsys):
    monkeypatch.setattr(ga, "look", lambda now: (_check([_record("GHSA-aaaa")]), "3.9"))
    assert ga.main([]) == 1
    out = capsys.readouterr().out
    assert "Made_Up.client 1.2.3" in out and "GHSA-aaaa" in out and "1.3.0" in out and "SECURITY.md" in out


# -- what the public sees --------------------------------------------------------
KEEP = ga.keep_issue
NOW = datetime(2030, 1, 10, 6, 41, tzinfo=timezone.utc)


class GitHub:
    def __init__(self, *issues):
        self.issues, self.writes = list(issues), []

    def __call__(self, path, method="GET", payload=None):
        if method == "GET":
            return self.issues
        self.writes.append((method, path.removeprefix("repos/made/up/issues"), payload))
        return {"number": 7}


def _issue(days=0, login=ga.BOT, title=ga.TITLE):
    quiet_since = (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"number": 5, "title": title, "user": {"login": login}, "body": "", "updated_at": quiet_since}


@pytest.mark.parametrize("issues", [(), (_issue(days=40),)])
def test_the_log_and_the_issue_are_the_same_whatever_the_check_found(monkeypatch, capsys, issues):
    seen = []
    for ids in (["GHSA-aaaa"], ["GHSA-bbbb", "CVE-2029-1", "GHSA-cccc"]):
        monkeypatch.setattr(ga, "look", lambda now, ids=ids: (_check([_record(i) for i in ids]), "3.9"))
        github = GitHub(*issues)
        monkeypatch.setattr(ga, "keep_issue", lambda repo, something, now, real=KEEP, g=github:
                            real(repo, something, NOW, g))
        assert ga.main(["--issue", "made/up"]) == 0
        assert len(github.writes) == 1
        out = capsys.readouterr()
        seen.append((out.out, out.err, github.writes))
    assert seen[0] == seen[1]
    assert not re.search(r"made.up.client|1\.2\.3|1\.3\.0|GHSA|CVE", str(seen), re.I)


def test_a_check_that_fails_is_red_and_keeps_the_reason_out_of_the_public_log(monkeypatch, capsys):
    def down(now):
        raise ga.CannotAsk("made-up-client 1.2.3 GHSA-aaaa")
    monkeypatch.setattr(ga, "look", down)
    assert ga.main(["--issue", "made/up"]) == 2
    out = "".join(capsys.readouterr())
    assert out.startswith("::error::") and "made-up-client" not in out and "GHSA" not in out
    assert ga.main([]) == 2
    assert "made-up-client" in capsys.readouterr().out


def test_an_issue_not_written_is_red_and_says_why(monkeypatch, capsys):
    def refused(*a):
        raise ga.CannotAsk("403")
    monkeypatch.setattr(ga, "look", lambda now: (_check([_record("GHSA-aaaa")]), "3.9"))
    monkeypatch.setattr(ga, "keep_issue", refused)
    assert ga.main(["--issue", "made/up"]) == 2
    out = capsys.readouterr().out
    assert out.startswith("::error::") and "403" in out and "GHSA" not in out


# -- the one issue ---------------------------------------------------------------
def test_something_to_look_at_opens_one_issue():
    github = GitHub(_issue(login="someone"), _issue(title="Another"))
    ga.keep_issue("made/up", True, NOW, github)
    [(method, path, payload)] = github.writes
    assert (method, path, payload["title"], payload["body"]) == ("POST", "", ga.TITLE, ga.BODY)


@pytest.mark.parametrize("days, writes", [
    (29, []), (30, [("POST", "/5/comments", {"body": ga.REMINDER})])])
def test_an_open_issue_gets_a_reminder_only_after_30_quiet_days(days, writes):
    github = GitHub(_issue(days=days))
    ga.keep_issue("made/up", True, NOW, github)
    assert github.writes == writes


def test_with_nothing_left_the_open_issue_closes():
    github = GitHub(_issue(login="someone"), _issue(days=40))
    ga.keep_issue("made/up", False, NOW, github)
    assert github.writes == [("PATCH", "/5", {"state": "closed"})]
    github = GitHub(_issue(login="someone"))
    ga.keep_issue("made/up", False, NOW, github)
    assert github.writes == []


# -- the workflow ----------------------------------------------------------------
def test_the_workflow_runs_on_a_schedule_with_the_least_it_needs():
    if not WORKFLOW.exists():
        pytest.skip("this copy of the repository has no workflow files")
    text = WORKFLOW.read_text()
    assert re.search(r"schedule:\n\s+- cron:", text)
    assert re.search(r"^permissions: \{\}$", text, re.M)
    assert re.findall(r"^    if: (.+)$", text, re.M) == ["github.ref == 'refs/heads/main'"]
    assert re.findall(r"run: (.+)", text) == ['python3 scripts/dev/gate_advisories.py --issue "$GITHUB_REPOSITORY"']
    assert re.findall(r"^\s+([a-z-]+): (write|read)$", text, re.M) == [("contents", "read"), ("issues", "write")]
    assert all(re.search(r"@[0-9a-f]{40}\b", u) for u in re.findall(r"uses: (.+)", text))
