#!/usr/bin/env python3
"""Changelog fragments: one file per change in changelog.d/, folded into
CHANGELOG.md when a version is named (changelog.d/README.md, CONTRIBUTING.md).

A pull request adds `changelog.d/<branch>.md` with one or more entries in the
form CHANGELOG.md holds them: a line that starts with "- ", and the lines
under it indented. No pull request edits CHANGELOG.md under "## Unreleased",
so two pull requests never change the same lines and a squash merge never
conflicts on the changelog.

    changelog_fragments.py list [--json]       the entries the next fold writes, newest first; changes nothing
    changelog_fragments.py check               every fragment parses; each one that does not is named
    changelog_fragments.py fold --version vX.Y.Z [--date YYYY-MM-DD]
                                               the entries under "## vX.Y.Z (date)", the fragments removed
    changelog_fragments.py lint --base REV --head REV [--branch NAME]
                                               a pull request adds no entry under "## Unreleased" (CI)

Where the entries go:

- Every release: CI writes the GitHub Release of each signed tag with
  scripts/release_notes.py, which puts the entries of the fragments the
  release added under "What changed" (release_entries below). No commit is
  made for it: main takes a commit only through a pull request with a green
  `ci` check, so CI cannot write CHANGELOG.md on main.
- A named version (a `#minor` or `#major` release): the maintainer runs
  `fold --version` on a branch and merges it with the marker. The fold moves
  every fragment, and the entries "## Unreleased" still holds from before
  changelog.d/, into a new "## vX.Y.Z (date)" section, newest first, and
  leaves "## Unreleased" with the one line that points at changelog.d/.

Order: newest first, as CHANGELOG.md always has. A fragment's place is the
first-parent commit that added it, so the order is the merge order on main;
one that no commit has added yet counts as newest, and fragments one commit
added (or none) go by file name. Entries keep their order inside a fragment.

The fold never loses or repeats an entry: it checks the text it is about to
write holds every entry exactly once before it writes, writes CHANGELOG.md
whole (a temporary file renamed over it), and only then removes the
fragments. An entry already in the version's section is not written again,
so a second run, or a run after one cut short, changes nothing.

Standard library and git only.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

DIR = "changelog.d"
README = "README.md"
CHANGELOG = "CHANGELOG.md"
UNRELEASED = "## Unreleased"
# The one line "## Unreleased" holds once entries live in changelog.d/.
POINTER = ("Each change since the last version is a file in `changelog.d/`;\n"
           "`python3 scripts/changelog_fragments.py list` prints them, newest first.")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.md$")
VERSION_RE = re.compile(r"^v\d+\.\d+\.\d+$")
HEADING_RE = re.compile(r"^## ")


class FragmentError(Exception):
    """One or more problems, each naming its file and line."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("\n".join(problems))


def _git(repo, *args: str, check: bool = True) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", LC_ALL="C", LANG="C")
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                       timeout=120, env=env)
    if r.returncode != 0:
        if check:
            raise FragmentError([f"git {args[0]}: {(r.stderr or '').strip()[:300]}"])
        return ""
    return r.stdout


def key(entry: str) -> str:
    """The entry with its whitespace collapsed: two entries are the same
    entry when their keys match."""
    return " ".join(entry.split())


# ── parsing ──────────────────────────────────────────────────────────

FORM = ('an entry is a line that starts with "- ", and the lines under it '
        'are indented by two spaces')


def parse_entries(text: str, name: str) -> list[str]:
    """The entries of one fragment, in file order. Raises FragmentError
    naming the file and the line for anything that is not an entry."""
    entries: list[list[str]] = []
    problems: list[str] = []
    lines = (text or "").lstrip("﻿").replace("\r\n", "\n").split("\n")
    for n, raw in enumerate(lines, 1):
        line = raw.rstrip()
        if not line:
            if entries:
                entries[-1].append("")
            continue
        if line.startswith("- "):
            entries.append([line])
        elif line[0] in " \t":
            if not entries:
                problems.append(f"{name}: line {n}: indented text before the first entry; {FORM}")
            else:
                entries[-1].append(line)
        elif line == "-":
            problems.append(f"{name}: line {n}: an entry with no text")
        else:
            hint = ""
            if line.startswith(("* ", "+ ")):
                hint = ' (start it with "- ")'
            elif line.startswith("#"):
                hint = " (a fragment holds entries only; the fold writes the heading)"
            problems.append(f"{name}: line {n}: not part of an entry{hint}; {FORM}")
    if not entries and not problems:
        problems.append(f"{name}: no entry; {FORM}")
    if problems:
        raise FragmentError(problems)
    out = []
    for e in entries:
        while e and not e[-1]:
            e.pop()
        out.append("\n".join(e))
    return out


def split_changelog(text: str) -> tuple[str, list[str], str]:
    """(head, unreleased, rest): the text up to and with the "## Unreleased"
    line, the lines of its section, and the text from the next "## "
    heading on."""
    lines = text.split("\n")
    try:
        start = next(i for i, ln in enumerate(lines) if ln.rstrip() == UNRELEASED)
    except StopIteration:
        raise FragmentError([f"{CHANGELOG}: no '{UNRELEASED}' heading"]) from None
    end = next((i for i in range(start + 1, len(lines)) if HEADING_RE.match(lines[i])), len(lines))
    head = "\n".join(lines[:start + 1])
    rest = "\n".join(lines[end:])
    return head, lines[start + 1:end], rest


def section_entries(lines: list[str], where: str, *, strict: bool) -> tuple[list[str], list[str]]:
    """(entries, prose) of a CHANGELOG.md section. Prose is every paragraph
    outside an entry. With `strict`, a paragraph that is not about
    changelog.d/ is an error: the fold would drop it."""
    entries: list[list[str]] = []
    prose: list[list[str]] = []
    current = None
    for raw in lines:
        line = raw.rstrip()
        if line.startswith("- "):
            current = ["entry", [line]]
            entries.append(current[1])
        elif not line:
            if current and current[0] == "entry":
                current[1].append("")
            elif current:
                current = None
        elif line[0] in " \t" and current and current[0] == "entry":
            current[1].append(line)
        else:
            if not current or current[0] != "prose":
                current = ["prose", []]
                prose.append(current[1])
            current[1].append(line)
    out = []
    for e in entries:
        while e and not e[-1]:
            e.pop()
        out.append("\n".join(e))
    paragraphs = ["\n".join(p) for p in prose]
    if strict:
        odd = [p for p in paragraphs if DIR not in p]
        if odd:
            raise FragmentError([f"{CHANGELOG}: under '{where}' a paragraph is neither an entry "
                                 f"nor the line about {DIR}/, and the fold would drop it: "
                                 f"{odd[0].splitlines()[0][:80]!r}; move it into a fragment"])
    return out, paragraphs


# ── the fragments ────────────────────────────────────────────────────

def fragment_paths(repo) -> list[Path]:
    """The fragment files in changelog.d/, unordered. A file that cannot be
    a fragment is an error that names it."""
    d = Path(repo) / DIR
    if not d.is_dir():
        return []
    paths, problems = [], []
    for p in sorted(d.iterdir()):
        if p.name == README or p.name.startswith("."):
            continue
        if not p.is_file():
            problems.append(f"{DIR}/{p.name}: not a file; a fragment is {DIR}/<name>.md")
        elif not NAME_RE.match(p.name):
            problems.append(f"{DIR}/{p.name}: not a fragment name; use letters, digits, '.', "
                            "'-' and '_', ending in .md (the branch or the pull request)")
        else:
            paths.append(p)
    if problems:
        raise FragmentError(problems)
    return paths


def added_order(repo, span: str = "HEAD") -> dict[str, tuple[int, str]]:
    """{path: (index, sha)}: the first-parent commit in `span` that last
    added each file under changelog.d/, numbered in merge order. Empty
    outside a git repository."""
    log = _git(repo, "log", "--first-parent", "--reverse", "--diff-filter=A", "--name-only",
               "--format=%x1e%H", span, "--", f"{DIR}/", check=False)
    order: dict[str, tuple[int, str]] = {}
    for i, rec in enumerate(r for r in log.split("\x1e") if r.strip()):
        lines = [ln.strip() for ln in rec.strip().splitlines() if ln.strip()]
        sha, names = lines[0], lines[1:]
        for name in names:
            order[name] = (i, sha)
    return order


def read_fragments(repo) -> list[dict]:
    """[{"file", "entries", "sha", "commit"}], newest first: by the commit
    that added each one (`commit`, its place in merge order; None when no
    commit has added it yet, which counts as newest), then by file name.
    Raises FragmentError naming every fragment that does not parse."""
    paths = fragment_paths(repo)
    order = added_order(repo) if paths else {}
    frags, problems = [], []
    for p in paths:
        rel = f"{DIR}/{p.name}"
        try:
            entries = parse_entries(p.read_text(encoding="utf-8"), rel)
        except UnicodeDecodeError:
            problems.append(f"{rel}: not UTF-8 text")
            continue
        except FragmentError as e:
            problems += e.problems
            continue
        idx, sha = order.get(rel, (None, None))
        frags.append({"file": rel, "entries": entries, "sha": sha, "commit": idx})
    if problems:
        raise FragmentError(problems)
    frags.sort(key=lambda f: (f["commit"] is not None, -(f["commit"] or 0), f["file"]))
    return frags


# ── the fold ─────────────────────────────────────────────────────────

def unreleased(repo) -> list[dict]:
    """The entries the next fold writes, in the order it writes them:
    [{"text", "file", "sha"}]. The fragments newest first, then the entries
    "## Unreleased" holds from before changelog.d/; an entry that appears
    twice is listed once."""
    frags = read_fragments(repo)
    path = Path(repo) / CHANGELOG
    legacy: list[str] = []
    if path.exists():
        _, lines, _ = split_changelog(path.read_text(encoding="utf-8"))
        legacy, _ = section_entries(lines, UNRELEASED, strict=True)
    out, seen = [], set()
    for f in frags:
        for e in f["entries"]:
            if key(e) not in seen:
                seen.add(key(e))
                out.append({"text": e, "file": f["file"], "sha": f["sha"]})
    for e in legacy:
        if key(e) not in seen:
            seen.add(key(e))
            out.append({"text": e, "file": CHANGELOG, "sha": None})
    return out


def _version_section(rest: str, version: str) -> tuple[int, int] | None:
    """(start, end) line numbers of the "## <version>" section in `rest`."""
    lines = rest.split("\n")
    pat = re.compile(rf"^## {re.escape(version)}(?:\s|$)")
    for i, ln in enumerate(lines):
        if pat.match(ln):
            end = next((j for j in range(i + 1, len(lines)) if HEADING_RE.match(lines[j])), len(lines))
            return i, end
    return None


def folded_text(text: str, entries: list[str], version: str, date: str) -> str:
    """CHANGELOG.md with `entries` at the top of the "## <version>" section
    (made right under "## Unreleased" when there is none), and "## Unreleased"
    holding the pointer line only. An entry the section already has is not
    written again."""
    head, _, rest = split_changelog(text)
    span = _version_section(rest, version)
    lines = rest.split("\n")
    if span:
        start, end = span
        body = lines[start + 1:end]
        have = {key(e) for e in section_entries(body, version, strict=False)[0]}
        new = [e for e in entries if key(e) not in have]
        if new:
            # Above the section's first entry; prose under the heading stays first.
            at = next((i for i, ln in enumerate(body) if ln.startswith("- ")), None)
            if at is None:
                prose = "\n".join(body).strip("\n")
                body = [""] + ([prose, ""] if prose else []) + new + [""]
            else:
                body = body[:at] + new + body[at:]
            rest = "\n".join(lines[:start + 1] + body + lines[end:])
    elif entries:
        section = f"## {version} ({date})\n\n" + "\n".join(entries) + "\n"
        rest = section + ("\n" + rest if rest else "")
    out = f"{head}\n\n{POINTER}\n"
    return out + ("\n" + rest if rest else "")


def fold(repo, version: str, date: str | None = None) -> dict:
    """Moves every unreleased entry under "## <version> (<date>)" in
    CHANGELOG.md and removes the fragments: {"entries", "removed",
    "changed"}. Raises FragmentError when a fragment does not parse, the
    version is already tagged, or the written text would lose or repeat an
    entry; nothing changes then."""
    if not VERSION_RE.match(version or ""):
        raise FragmentError([f"{version!r} is not a version (vX.Y.Z)"])
    if _git(repo, "rev-parse", "-q", "--verify", f"refs/tags/{version}", check=False).strip():
        raise FragmentError([f"{version} is already released (the tag exists); fold under the next version"])
    date = date or _dt.date.today().isoformat()
    path = Path(repo) / CHANGELOG
    if not path.exists():
        raise FragmentError([f"{CHANGELOG}: not found in {repo}"])
    text = path.read_text(encoding="utf-8")
    frags = read_fragments(repo)
    items = unreleased(repo)
    entries = [i["text"] for i in items]
    if not entries and not frags:
        return {"entries": 0, "removed": [], "changed": False}
    new_text = folded_text(text, entries, version, date)
    _verify(new_text, entries, version)
    changed = new_text != text
    if changed:
        _write(path, new_text)
    removed = []
    for f in frags:
        (Path(repo) / f["file"]).unlink()
        removed.append(f["file"])
    return {"entries": len(entries), "removed": removed, "changed": changed or bool(removed)}


def _verify(text: str, entries: list[str], version: str) -> None:
    """Every entry is in the version's section exactly once, and
    "## Unreleased" holds none."""
    _, lines, rest = split_changelog(text)
    left, _ = section_entries(lines, UNRELEASED, strict=False)
    if left:
        raise FragmentError([f"the fold left {len(left)} entries under '{UNRELEASED}' (a bug); nothing written"])
    span = _version_section(rest, version)
    if not span:
        if entries:
            raise FragmentError([f"the fold wrote no '## {version}' section (a bug); nothing written"])
        return
    got = [key(e) for e in section_entries(rest.split("\n")[span[0] + 1:span[1]], version, strict=False)[0]]
    for e in entries:
        if got.count(key(e)) != 1:
            raise FragmentError([f"the fold would write this entry {got.count(key(e))} times (a bug); "
                                 f"nothing written: {e.splitlines()[0][:80]}"])


def _write(path: Path, text: str) -> None:
    mode = path.stat().st_mode & 0o777
    fd, tmp = tempfile.mkstemp(prefix=".changelog-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ── a release's entries (scripts/release_notes.py) ───────────────────

def _show(repo, rev: str, path: str) -> str | None:
    try:
        return _git(repo, "show", f"{rev}:{path}")
    except FragmentError:
        return None


def release_entries(repo, previous: str | None, tag: str, warn=None) -> list[dict]:
    """[{"text", "file", "sha"}]: the entries of the fragments that the
    first-parent commits in PREVIOUS..TAG added, in merge order. A fragment
    is read as it stands at TAG, or as its commit added it when a fold in the
    range removed it. One that does not parse is left out with a warning;
    release notes never fail on a fragment."""
    span = f"{previous}..{tag}" if previous else tag
    out, seen = [], set()
    order = added_order(repo, span)
    for path, (_, sha) in sorted(order.items(), key=lambda kv: (kv[1][0], kv[0])):
        name = path.rsplit("/", 1)[-1]
        if name == README or not NAME_RE.match(name) or path.count("/") != 1:
            continue
        text = _show(repo, tag, path)
        if text is None:
            text = _show(repo, sha, path)
        try:
            entries = parse_entries(text or "", path)
        except FragmentError as e:
            if warn:
                warn(f"{path}: left out of the notes: {e.problems[0]}")
            continue
        for entry in entries:
            if key(entry) not in seen:
                seen.add(key(entry))
                out.append({"text": entry, "file": path, "sha": sha})
    return out


# ── the pull request lint (CI) ───────────────────────────────────────

def _tree_has(repo, rev: str, path: str) -> bool:
    return bool(_git(repo, "ls-tree", "--name-only", rev, "--", path, check=False).strip())


def lint(repo, base: str, head: str, branch: str = "") -> tuple[list[str], list[str]]:
    """(problems, notes) for a pull request from `base` to `head`. A problem
    is an entry the pull request adds or changes under "## Unreleased" in
    CHANGELOG.md, or a fragment at `head` that does not parse. A branch
    whose merge base predates changelog.d/ is not held to it: it was cut
    before the rule existed (a note says so)."""
    problems: list[str] = []
    notes: list[str] = []
    mb = _git(repo, "merge-base", base, head).strip()
    for path in _git(repo, "ls-tree", "--name-only", head, f"{DIR}/", check=False).splitlines():
        name = path.rsplit("/", 1)[-1]
        if name == README or name.startswith("."):
            continue
        if not NAME_RE.match(name):
            problems.append(f"{path}: not a fragment name; use letters, digits, '.', '-' "
                            "and '_', ending in .md")
            continue
        try:
            parse_entries(_show(repo, head, path) or "", path)
        except FragmentError as e:
            problems += e.problems
    if not _tree_has(repo, mb, f"{DIR}/{README}"):
        notes.append(f"this branch starts at {mb[:7]}, before {DIR}/ existed: its {CHANGELOG} "
                     "entries are taken as they are (a branch that merges main again is held "
                     f"to {DIR}/)")
        return problems, notes
    old, new = _show(repo, mb, CHANGELOG) or "", _show(repo, head, CHANGELOG) or ""
    if old == new:
        return problems, notes

    def entries_of(text: str) -> list[str]:
        try:
            _, lines, _ = split_changelog(text)
        except FragmentError:
            return []
        return section_entries(lines, UNRELEASED, strict=False)[0]

    have = {key(e) for e in entries_of(old)}
    added = [e for e in entries_of(new) if key(e) not in have]
    if added:
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", branch or "").strip("-.") or "<branch>"
        problems.append(
            f"{CHANGELOG}: this pull request adds or changes {len(added)} "
            f"entr{'y' if len(added) == 1 else 'ies'} under '{UNRELEASED}'. Put "
            f"{'it' if len(added) == 1 else 'them'} in a file of its own instead, "
            f"{DIR}/{slug}.md ({DIR}/{README}), and leave {CHANGELOG} as main has it: "
            f"git checkout origin/main -- {CHANGELOG}. A named version folds the files in "
            "(scripts/changelog_fragments.py fold).")
        for e in added:
            problems.append(f"  {e.splitlines()[0][:100]}")
    return problems, notes


# ── command line ─────────────────────────────────────────────────────

def _repo_root(start: str) -> Path:
    top = _git(start, "rev-parse", "--show-toplevel", check=False).strip()
    return Path(top or start).resolve()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="changelog fragments (changelog.d/README.md)")
    ap.add_argument("--repo", default=".", help="the repository (default: the one holding .)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_list = sub.add_parser("list", help="the entries the next fold writes; changes nothing")
    p_list.add_argument("--json", action="store_true")
    sub.add_parser("check", help="every fragment parses")
    p_fold = sub.add_parser("fold", help="the entries under a new version in CHANGELOG.md")
    p_fold.add_argument("--version", required=True, help="vX.Y.Z")
    p_fold.add_argument("--date", help="YYYY-MM-DD (default: today)")
    p_lint = sub.add_parser("lint", help="a pull request adds no entry under ## Unreleased")
    p_lint.add_argument("--base", required=True)
    p_lint.add_argument("--head", required=True)
    p_lint.add_argument("--branch", default="", help="the pull request's branch, for the file name it suggests")
    a = ap.parse_args(argv)
    repo = _repo_root(a.repo)
    try:
        if a.cmd == "list":
            items = unreleased(repo)
            if a.json:
                print(json.dumps(items, indent=1))
            elif items:
                print("\n".join(i["text"] for i in items))
            else:
                print("changelog: no unreleased entries", file=sys.stderr)
            return 0
        if a.cmd == "check":
            read_fragments(repo)
            p = repo / CHANGELOG
            if p.exists():
                _, lines, _ = split_changelog(p.read_text(encoding="utf-8"))
                section_entries(lines, UNRELEASED, strict=True)
            print(f"changelog: {len(fragment_paths(repo))} fragments parse")
            return 0
        if a.cmd == "fold":
            if a.date and not re.match(r"^\d{4}-\d{2}-\d{2}$", a.date):
                ap.error("--date is YYYY-MM-DD")
            r = fold(repo, a.version, a.date)
            if not r["changed"]:
                print("changelog: nothing to fold")
                return 0
            print(f"changelog: {r['entries']} entries under '## {a.version}' in {CHANGELOG}; "
                  f"{len(r['removed'])} fragments removed")
            print(f"  stage them: git add {CHANGELOG} {DIR}")
            return 0
        if a.cmd == "lint":
            problems, notes = lint(repo, a.base, a.head, a.branch)
            for n in notes:
                print(f"changelog lint: {n}")
            if problems:
                print("changelog lint failed:", file=sys.stderr)
                for p in problems:
                    print(p, file=sys.stderr)
                return 1
            print("changelog lint: ok")
            return 0
    except FragmentError as e:
        print("changelog: " + "\nchangelog: ".join(e.problems), file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
