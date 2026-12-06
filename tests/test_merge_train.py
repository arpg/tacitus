"""The merge train (scripts/merge-train.sh): the plan simulates each squash
merge against the main the ones before it would leave, and finds a clean
chain and a conflict only the chain has, changing nothing; --go merges in
the order given once each `ci` check is green, stops on a red check, a
conflict, a draft or the timeout with what to do next, never merges out of
order, and goes on from where it stopped when run again.

Each test has a bare repository that plays GitHub, a clone the train runs
in, and a stub `gh` first on PATH (tests/merge_train_gh_stub.py) that
answers from a state file and squash merges into the bare repository as
GitHub does. Nothing reaches the network."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent
SCRIPT = REPO / "scripts" / "merge-train.sh"
sys.path.insert(0, str(TESTS))
import host_tools  # noqa: E402  (PATHs that never reach the host's crontab, systemctl, pip)

GIT_ID = ["-c", "user.name=Train Test", "-c", "user.email=train@example.invalid",
          "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main"]


def _git_env() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return env


def git(cwd, *args) -> str:
    r = subprocess.run(["git", *GIT_ID, *args], cwd=str(cwd), capture_output=True, text=True,
                       env=_git_env())
    assert r.returncode == 0, f"git {args}: {r.stderr}"
    return r.stdout.strip()


def _merge_tree_ok() -> bool:
    r = subprocess.run(["git", "merge-tree", "-h"], capture_output=True, text=True)
    return "--write-tree" in (r.stdout + r.stderr)


pytestmark = pytest.mark.skipif(not _merge_tree_ok(), reason="git without merge-tree --write-tree")

CHANGELOG = "# Changelog\n\n## Unreleased\n\n- **An older entry.** Shipped.\n"


def ck(state: str, name: str = "ci", run: int = 11) -> dict:
    """One check run as gh reports it: pass, fail or pending."""
    url = f"https://github.com/o/n/actions/runs/{run}/job/{run}0"
    if state == "pending":
        return {"__typename": "CheckRun", "name": name, "status": "IN_PROGRESS", "conclusion": "",
                "detailsUrl": url, "workflowName": "CI"}
    return {"__typename": "CheckRun", "name": name, "status": "COMPLETED",
            "conclusion": "SUCCESS" if state == "pass" else "FAILURE", "detailsUrl": url, "workflowName": "CI"}


GREEN = [[ck("pass", "lint-and-validate"), ck("pass")]]


class World:
    """origin.git (GitHub), seed (where the pull requests are made), work
    (where the train runs), the stub gh and its state."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.origin = tmp / "origin.git"
        git(tmp, "init", "-q", "--bare", str(self.origin))
        self.seed = tmp / "seed"
        git(tmp, "clone", "-q", str(self.origin), str(self.seed))
        for name, text in (("README.md", "A project.\n"), ("CHANGELOG.md", CHANGELOG),
                           ("app.py", "one = 1\ntwo = 2\nthree = 3\n")):
            (self.seed / name).write_text(text)
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", "The first commit")
        git(self.seed, "push", "-q", "origin", "HEAD:refs/heads/main")
        self.work = tmp / "work"
        git(tmp, "clone", "-q", str(self.origin), str(self.work))
        self.stubs = tmp / "stubs"
        self.stubs.mkdir()
        gh = self.stubs / "gh"
        gh.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{TESTS / "merge_train_gh_stub.py"}" "$@"\n')
        gh.chmod(0o755)
        self.state_file = tmp / "gh-state.json"
        self.state = {"prs": {}, "merged": [], "calls": []}
        self.save()

    def save(self) -> None:
        self.state_file.write_text(json.dumps(self.state, indent=1))

    def load(self) -> dict:
        self.state = json.loads(self.state_file.read_text())
        return self.state

    def pr(self, n: int, files: dict, *, on: str = "main", checks=None, title: str = "", **extra) -> str:
        """A pull request #n: a branch from `on` (main, or another pull
        request's branch) with `files` written, pushed as refs/pull/n/head."""
        branch = f"topic-{n}"
        start = "origin/main" if on == "main" else on
        git(self.seed, "fetch", "-q", "origin")
        git(self.seed, "checkout", "-q", "-B", branch, start)
        for name, text in files.items():
            (self.seed / name).write_text(text)
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", f"Work for {n}")
        git(self.seed, "push", "-q", "-f", "origin", f"{branch}:refs/heads/{branch}",
            f"{branch}:refs/pull/{n}/head")
        self.state["prs"][str(n)] = dict({"title": title or f"Change {n}", "branch": branch,
                                          "state": "OPEN", "checks": checks or GREEN}, **extra)
        self.save()
        return git(self.seed, "rev-parse", "HEAD")

    def run(self, *args: str, timeout: int = 90) -> subprocess.CompletedProcess:
        env = _git_env()
        env.pop("MERGE_TRAIN_DEPLOY_DIR", None)
        env.update(PATH=host_tools.stub_path(self.stubs), MERGE_TRAIN_STUB_STATE=str(self.state_file),
                   MERGE_TRAIN_STUB_REPO=str(self.origin), MERGE_TRAIN_SETTLE="4")
        r = subprocess.run(["bash", str(SCRIPT), *args], cwd=str(self.work), env=env,
                           capture_output=True, text=True, timeout=timeout)
        self.load()
        return r

    def main_subjects(self) -> list[str]:
        return git(self.origin, "log", "--format=%s", "main").splitlines()

    def merge_calls(self) -> list[list[str]]:
        return [c for c in self.state["calls"] if c[:2] == ["pr", "merge"]]


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def changelog_with(line: str) -> str:
    return CHANGELOG.replace("## Unreleased\n\n", f"## Unreleased\n\n{line}\n")


def plan_line(out: str, n: int) -> str:
    return next(ln.strip() for ln in out.splitlines() if ln.strip().startswith(f"#{n} "))


# ── the plan ─────────────────────────────────────────────────────────

def test_the_plan_finds_a_clean_chain(world):
    world.pr(1, {"a.txt": "a\n"})
    world.pr(2, {"b.txt": "b\n"}, on="topic-1")
    world.pr(3, {"app.py": "one = 1\ntwo = 22\nthree = 3\n"})
    r = world.run("1", "2", "3")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "nothing is changed" in r.stdout
    assert plan_line(r.stdout, 1).startswith("#1 merges clean; ci green: Change 1")
    assert "#2 merges clean after #1; ci green" in r.stdout
    assert "#3 merges clean after #1 #2; ci green" in r.stdout
    assert "--go would merge 3 in this order." in r.stdout
    assert world.merge_calls() == [] and world.state["merged"] == []


def test_the_plan_finds_the_conflict_only_the_chain_has(world):
    world.pr(1, {"CHANGELOG.md": changelog_with("- **One.** First.")})
    world.pr(2, {"CHANGELOG.md": changelog_with("- **Two.** Second.")})
    world.pr(3, {"a.txt": "a\n"}, checks=[[ck("pending")]])
    # Alone, each merges clean against main.
    alone = world.run("2")
    assert "#2 merges clean; ci green" in alone.stdout, alone.stdout
    r = world.run("1", "2", "3")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "#1 merges clean; ci green" in r.stdout
    assert "#2 will conflict in CHANGELOG.md (after #1); ci green" in r.stdout
    assert "#3 merges clean after #1; not green yet (ci running)" in r.stdout
    assert "--go now would merge 1 and stop at #2: it will conflict in CHANGELOG.md." in r.stdout
    assert world.merge_calls() == []


def test_the_plan_changes_nothing(world):
    world.pr(1, {"a.txt": "a\n"})
    world.pr(2, {"CHANGELOG.md": changelog_with("- **Two.** Second.")}, checks=[[ck("fail")]])
    (world.work / "README.md").write_text("A local edit.\n")
    (world.work / "untracked.txt").write_text("mine\n")
    before_origin = git(world.origin, "for-each-ref")
    before_status = git(world.work, "status", "--porcelain")
    before_refs = set(git(world.work, "for-each-ref", "--format=%(refname) %(objectname)").splitlines())
    before_head = git(world.work, "rev-parse", "HEAD")
    r = world.run("1", "2")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "#2 merges clean after #1; ci failed" in r.stdout
    assert "stop at #2: its ci check failed" in r.stdout
    assert git(world.origin, "for-each-ref") == before_origin
    assert git(world.work, "status", "--porcelain") == before_status
    assert git(world.work, "rev-parse", "HEAD") == before_head
    after_refs = set(git(world.work, "for-each-ref", "--format=%(refname) %(objectname)").splitlines())
    assert {ln.split()[0] for ln in after_refs - before_refs} <= {
        "refs/merge-train/main", "refs/merge-train/pr/1", "refs/merge-train/pr/2"}
    assert before_refs <= after_refs
    assert all(c[:2] == ["pr", "view"] for c in world.state["calls"])


# ── the train ────────────────────────────────────────────────────────

def test_go_merges_in_order_and_names_the_deploy_command(world):
    heads = {n: world.pr(n, {f"f{n}.txt": f"{n}\n"}, on="main" if n == 1 else f"topic-{n - 1}")
             for n in (1, 2, 3)}
    before = git(world.work, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads", "refs/remotes")
    r = world.run("--go", "--poll", "0", "1", "2", "3")
    assert r.returncode == 0, r.stdout + r.stderr
    assert world.state["merged"] == [1, 2, 3]
    assert world.main_subjects() == ["Change 3 (#3)", "Change 2 (#2)", "Change 1 (#1)", "The first commit"]
    assert git(world.origin, "ls-tree", "--name-only", "main").split() == [
        "CHANGELOG.md", "README.md", "app.py", "f1.txt", "f2.txt", "f3.txt"]
    for call, n in zip(world.merge_calls(), (1, 2, 3)):
        assert call[2] == str(n) and "--squash" in call
        assert call[call.index("--match-head-commit") + 1] == heads[n]
    assert "violations" not in world.state
    assert "Merge train: 3 merged, nothing stopped." in r.stdout
    for n in (1, 2, 3):
        assert re.search(rf"#{n}  merged in [0-9a-f]{{7}}: Change {n}", r.stdout)
    assert f"To deploy (not run): git -C {world.work} pull" in r.stdout
    assert git(world.work, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads",
               "refs/remotes") == before, "the train moves no branch of the checkout"


def test_go_stops_on_a_red_check_and_goes_on_when_run_again(world):
    world.pr(1, {"f1.txt": "1\n"})
    world.pr(2, {"f2.txt": "2\n"}, checks=[[ck("fail", "wall (ubuntu-latest)", run=4242), ck("fail", run=4242)]])
    world.pr(3, {"f3.txt": "3\n"})
    r = world.run("--go", "--poll", "0", "1", "2", "3")
    assert r.returncode == 2, r.stdout + r.stderr
    assert world.state["merged"] == [1]
    assert "#2  stopped: its ci check failed (failed jobs: wall (ubuntu-latest))" in r.stdout
    assert "gh run view 4242 --log-failed" in r.stdout
    assert "#3  not reached" in r.stdout
    assert re.search(r"merge-train\.sh --go 2 3$", r.stdout, re.M)
    assert "To deploy (not run):" in r.stdout
    world.state["prs"]["2"]["checks"] = GREEN
    world.save()
    again = world.run("--go", "--poll", "0", "1", "2", "3")
    assert again.returncode == 0, again.stdout + again.stderr
    assert "#1 merged already" in again.stdout
    assert world.state["merged"] == [1, 2, 3]
    assert world.main_subjects()[:3] == ["Change 3 (#3)", "Change 2 (#2)", "Change 1 (#1)"]
    assert [c[2] for c in world.merge_calls()] == ["1", "2", "3"]


def test_go_waits_for_a_running_check_and_merges_only_once_green(world):
    world.pr(1, {"f1.txt": "1\n"}, checks=[[ck("pending")], [ck("pending")], [], [ck("pending")], GREEN[0]])
    r = world.run("--go", "--poll", "0", "1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(r"#1 ci pending on [0-9a-f]{7}, waited", r.stdout)
    assert re.search(r"#1 ci not started on [0-9a-f]{7}", r.stdout)
    assert world.state["merged"] == [1]
    calls = world.state["calls"]
    assert calls.index(world.merge_calls()[0]) == len(calls) - 2, "one merge, after the green read"


def test_go_stops_at_a_conflict_with_the_commands_to_resolve_it(world):
    world.pr(1, {"CHANGELOG.md": changelog_with("- **One.** First.")})
    world.pr(2, {"CHANGELOG.md": changelog_with("- **Two.** Second.")})
    world.pr(3, {"f3.txt": "3\n"})
    r = world.run("--go", "--poll", "0", "1", "2", "3")
    assert r.returncode == 2, r.stdout + r.stderr
    assert world.state["merged"] == [1]
    assert "#2  stopped: it conflicts with main in CHANGELOG.md" in r.stdout
    for line in ("gh pr checkout 2", "git fetch origin main", "git merge origin/main",
                 "git add CHANGELOG.md && git commit", "git push"):
        assert f"  {line}" in r.stdout, line
    assert re.search(r"merge-train\.sh --go 2 3$", r.stdout, re.M)
    assert "#3  not reached" in r.stdout
    assert [c[2] for c in world.merge_calls()] == ["1"], "nothing after the stop is merged"


def test_go_stops_when_the_check_stays_pending(world):
    world.pr(1, {"f1.txt": "1\n"}, checks=[[ck("pending")]])
    r = world.run("--go", "--poll", "0.1", "--timeout", "1s", "1")
    assert r.returncode == 2, r.stdout + r.stderr
    assert "#1  stopped: its ci check was not green after 1s (pending)" in r.stdout
    assert "--timeout" in r.stdout and world.merge_calls() == []
    assert "To deploy" not in r.stdout


def test_go_stops_at_a_draft_and_skips_nothing_past_it(world):
    world.pr(1, {"f1.txt": "1\n"}, draft=True)
    world.pr(2, {"f2.txt": "2\n"})
    r = world.run("--go", "--poll", "0", "1", "2")
    assert r.returncode == 2
    assert "#1  stopped: it is a draft" in r.stdout and "#2  not reached" in r.stdout
    assert world.merge_calls() == []


def test_go_stops_at_a_closed_pull_request(world):
    world.pr(1, {"f1.txt": "1\n"}, state="CLOSED")
    r = world.run("--go", "--poll", "0", "1")
    assert r.returncode == 2 and "#1  stopped: it is closed without a merge" in r.stdout


# ── the command line and the script ──────────────────────────────────

@pytest.mark.parametrize("args,needle", [
    ([], "usage:"),
    (["x1"], "'x1' is not a pull request number"),
    (["5", "#5"], "#5 is listed twice"),
    (["--frobnicate", "5"], "unknown option --frobnicate"),
    (["--timeout", "soon", "5"], "--timeout takes"),
    (["--remote", "nowhere", "5"], "no remote named 'nowhere'"),
])
def test_bad_arguments_are_refused(world, args, needle):
    r = world.run(*args)
    assert r.returncode == 1 and needle in r.stderr, r.stderr
    assert world.state["calls"] == []


def test_the_script_parses_and_never_pushes_or_arms_auto_merge():
    r = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    text = SCRIPT.read_text()
    assert "--auto" not in text and "--force" not in text and "--admin" not in text
    for line in text.splitlines():
        assert not re.match(r"\s*(git|ghr|gh)\s+push\b", line), line
        assert not re.match(r"\s*git\s+(checkout|switch|reset|merge|pull|rebase)\b", line), line
    assert chr(0x2014) not in text, "no em-dash"
    assert os.access(SCRIPT, os.X_OK)
