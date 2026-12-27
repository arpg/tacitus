"""scripts/dev/gate_advisories.py: the daily check of the Graph gate's Mac
packages for known advisories. Every package, id and version is made up, and
nothing here asks the network."""
from __future__ import annotations

import re
import sys
from datetime import date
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


@pytest.mark.parametrize("id_", ["GHSA-aaaa [x](https://example.org)", "@someone", "GHSA-`aaaa`"])
def test_an_id_that_is_not_one_stops_the_check(id_):
    """The issue is public, and the database's text goes into it."""
    for record in (_record(id_), _record("GHSA-aaaa", id_)):
        with pytest.raises(ga.CannotAsk):
            _check([record])


def test_a_fixed_version_that_is_not_one_stays_out_of_the_line():
    [found] = _check([_record("GHSA-aaaa", events=({"introduced": "0"}, {"fixed": "9.9 @all [x](y)"}))])
    assert found["fixed"] == "" and "@all" not in ga.line(found, "3.9")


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


@pytest.mark.parametrize("line", ["GHSA-aaaa", "GHSA-aaaa 2030-02-01", "GHSA-aaaa soon no proxy", "a/b 2030-02-01 x"])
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
    texts = []
    monkeypatch.setattr(ga, "keep_issue", lambda repo, text: texts.append(text) or "no issue is open")
    assert ga.main(["--issue", "made/up"]) == 0
    assert texts == [""]
    assert {"msal", "pyjwt", "cryptography"} <= set(asked)

    def down(*a):
        raise ga.CannotAsk("down")
    monkeypatch.setattr(ga, "check", down)
    assert ga.main(["--issue", "made/up"]) == 2
    assert "::error::Could not check" in capsys.readouterr().out


def test_findings_go_to_the_issue_and_an_issue_not_written_is_an_error(monkeypatch):
    found = _check([_record("GHSA-aaaa")])
    monkeypatch.setattr(ga, "check", lambda *a: found)
    sent = []
    monkeypatch.setattr(ga, "keep_issue", lambda repo, text: sent.append((repo, text)) or "opened #1")
    assert ga.main(["--issue", "made/up"]) == 0
    assert sent[0][0] == "made/up" and "GHSA-aaaa" in sent[0][1]
    assert ga.main([]) == 1

    def refused(repo, text):
        raise ga.CannotAsk("403")
    monkeypatch.setattr(ga, "keep_issue", refused)
    assert ga.main(["--issue", "made/up"]) == 2


# -- the one issue ---------------------------------------------------------------
class GitHub:
    def __init__(self, *issues):
        self.issues, self.writes = list(issues), []

    def __call__(self, path, method="GET", payload=None):
        if method == "GET":
            return self.issues
        self.writes.append((method, path.removeprefix("repos/made/up/issues"), payload))
        return {"number": 7}


def _issue(text, login=ga.BOT, title=ga.TITLE):
    return {"number": 5, "title": title, "user": {"login": login}, "body": text}


def _text(*ids):
    return ga.body(_check([_record(i) for i in ids]), "3.9")


def test_the_first_advisory_opens_an_issue():
    github = GitHub(_issue("", login="someone"), _issue("", title="Another"))
    ga.keep_issue("made/up", _text("GHSA-aaaa"), github)
    [(method, path, payload)] = github.writes
    assert (method, path, payload["title"]) == ("POST", "", ga.TITLE)


def test_the_same_list_writes_nothing():
    github = GitHub(_issue(_text("GHSA-aaaa").replace("\n", "\r\n")))
    ga.keep_issue("made/up", _text("GHSA-aaaa"), github)
    assert github.writes == []


def test_a_new_advisory_updates_the_open_issue_and_says_which():
    github = GitHub(_issue(_text("GHSA-aaaa")))
    ga.keep_issue("made/up", _text("GHSA-aaaa", "GHSA-bbbb"), github)
    assert [(m, p) for m, p, _ in github.writes] == [("POST", "/5/comments"), ("PATCH", "/5")]
    assert github.writes[0][2]["body"] == "New in the list: GHSA-bbbb."


def test_with_nothing_left_the_open_issue_closes_and_one_that_comes_back_gets_a_new_one():
    github = GitHub(_issue("", login="someone"), _issue(_text("GHSA-aaaa")))
    ga.keep_issue("made/up", "", github)
    assert github.writes == [("PATCH", "/5", {"state": "closed"})]
    github = GitHub(_issue("", login="someone"))
    ga.keep_issue("made/up", "", github)
    assert github.writes == []
    ga.keep_issue("made/up", _text("GHSA-aaaa"), github)
    assert [(m, p) for m, p, _ in github.writes] == [("POST", "")]


def test_one_that_is_done_leaves_the_list_without_a_comment():
    github = GitHub(_issue(_text("GHSA-aaaa", "GHSA-bbbb")))
    ga.keep_issue("made/up", _text("GHSA-bbbb"), github)
    assert [(m, p) for m, p, _ in github.writes] == [("PATCH", "/5")]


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
