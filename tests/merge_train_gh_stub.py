"""A stand-in for `gh` in tests/test_merge_train.py: the pull request
commands scripts/merge-train.sh runs, answered from a JSON state file and a
local bare repository that plays GitHub.

  MERGE_TRAIN_STUB_STATE  {"prs": {"<n>": {...}}, "merged": [<n>, ...], "calls": [[arg, ...], ...]}
  MERGE_TRAIN_STUB_REPO   the bare repository: refs/heads/main and refs/pull/<n>/head

A pull request: {"title", "branch", "state" (OPEN, CLOSED or MERGED),
"draft", "base", "checks": [[check, ...], ...], "merge_commit"}. A check is
what `gh pr view --json statusCheckRollup` gives for a check run. Each read
of the checks takes the first list, and drops it while more than one is
left, so a test scripts a check that runs, then passes.

`gh pr merge` refuses what GitHub refuses: a required `ci` check that is
not green on the head, a conflict with main, a head other than
--match-head-commit, a closed pull request. It squash merges as GitHub does:
one commit on main, its tree main merged with the head, its subject the
title and "(#N)". Every call is logged in the state, so a test reads the
order of the merges and every flag the train passed.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

STATE = Path(os.environ["MERGE_TRAIN_STUB_STATE"])
REPO = os.environ["MERGE_TRAIN_STUB_REPO"]
ID = ["-c", "user.name=GitHub Stub", "-c", "user.email=stub@example.invalid", "-c", "commit.gpgsign=false"]


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    r = subprocess.run(["git", *ID, "-C", REPO, *args], capture_output=True, text=True, env=env)
    if check and r.returncode not in (0, 1):
        sys.exit(f"stub gh: git {args}: {r.stderr}")
    return r


def load() -> dict:
    return json.loads(STATE.read_text())


def save(state: dict) -> None:
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(STATE)


def head_of(n: str) -> str:
    return git("rev-parse", f"refs/pull/{n}/head").stdout.strip()


def merge_tree(n: str):
    """(tree, clean) of main merged with the pull request's head."""
    r = git("merge-tree", "--write-tree", "--no-messages", "refs/heads/main", f"refs/pull/{n}/head")
    return r.stdout.split("\n", 1)[0].strip(), r.returncode == 0


def checks(pr: dict, consume: bool) -> list:
    seq = pr.setdefault("checks", [[]])
    now = seq[0] if seq else []
    if consume and len(seq) > 1:
        seq.pop(0)
    return now


def ci_green(snapshot: list) -> bool:
    ci = [c for c in snapshot if c.get("name") == "ci"]
    return bool(ci) and all(c.get("status") == "COMPLETED" and c.get("conclusion") == "SUCCESS" for c in ci)


def strip_repo(args: list) -> list:
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a in ("-R", "--repo"):
            skip = True
        else:
            out.append(a)
    return out


def view(state: dict, n: str, fields: list) -> int:
    pr = state["prs"].get(n)
    if pr is None:
        print(f"GraphQL: Could not resolve to a PullRequest with the number of {n}.", file=sys.stderr)
        return 1
    _, clean = merge_tree(n) if pr.get("state", "OPEN") == "OPEN" else ("", True)
    doc = {
        "number": int(n),
        "state": pr.get("state", "OPEN"),
        "isDraft": bool(pr.get("draft")),
        "title": pr["title"],
        "baseRefName": pr.get("base", "main"),
        "headRefName": pr["branch"],
        "headRefOid": head_of(n),
        "mergeCommit": {"oid": pr["merge_commit"]} if pr.get("merge_commit") else None,
        "mergeable": pr.get("mergeable") or ("MERGEABLE" if clean else "CONFLICTING"),
        "url": f"https://github.com/o/n/pull/{n}",
    }
    if "statusCheckRollup" in fields:
        doc["statusCheckRollup"] = checks(pr, consume=True)
    print(json.dumps({k: doc[k] for k in fields if k in doc}))
    return 0


def merge(state: dict, n: str, flags: list) -> int:
    pr = state["prs"].get(n)
    if pr is None:
        print(f"no pull request #{n}", file=sys.stderr)
        return 1
    for bad in ("--auto", "--admin", "--merge", "--rebase", "--delete-branch", "-d"):
        if bad in flags:
            state.setdefault("violations", []).append(f"#{n} {bad}")
    if "--squash" not in flags:
        print("stub gh: only squash merges are allowed here", file=sys.stderr)
        return 1
    if pr.get("state", "OPEN") != "OPEN":
        print(f"Pull request #{n} is not open", file=sys.stderr)
        return 1
    head = head_of(n)
    if "--match-head-commit" in flags:
        want = flags[flags.index("--match-head-commit") + 1]
        if want != head:
            print("GraphQL: Head branch was modified. Review and try the merge again.", file=sys.stderr)
            return 1
    if not ci_green(checks(pr, consume=False)):
        print(f"X Pull request #{n} is not mergeable: the base branch policy prohibits the merge.",
              file=sys.stderr)
        return 1
    tree, clean = merge_tree(n)
    if not clean:
        print(f"X Pull request #{n} is not mergeable: the merge commit cannot be cleanly created.",
              file=sys.stderr)
        return 1
    main = git("rev-parse", "refs/heads/main").stdout.strip()
    sha = git("commit-tree", tree, "-p", main, "-m", f"{pr['title']} (#{n})").stdout.strip()
    git("update-ref", "refs/heads/main", sha, main)
    pr.update(state="MERGED", merge_commit=sha)
    state["merged"].append(int(n))
    print(f"✓ Squashed and merged pull request #{n}")
    return 0


def main(argv: list) -> int:
    state = load()
    state.setdefault("calls", []).append(argv)
    args = strip_repo(argv)
    rc = 2
    if args[:2] == ["pr", "view"] and len(args) >= 3:
        fields = args[args.index("--json") + 1].split(",") if "--json" in args else []
        rc = view(state, args[2].lstrip("#"), fields)
    elif args[:2] == ["pr", "merge"] and len(args) >= 3:
        rc = merge(state, args[2].lstrip("#"), args[3:])
    else:
        print(f"stub gh: not stubbed: {argv}", file=sys.stderr)
    save(state)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
