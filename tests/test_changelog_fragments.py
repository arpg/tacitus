"""Changelog fragments (scripts/changelog_fragments.py, changelog.d/README.md):
a change's entry is a file in changelog.d/; the fold moves the files into
CHANGELOG.md under a named version, in a stable order, with no entry lost
or written twice, and a second run changes nothing; a malformed fragment is
named; the pull request lint fails an entry added under "## Unreleased" and
lets the fold and a branch cut before changelog.d/ through; and each
release's notes list the entries the release added.

Every repository is a temp one made here; nothing reaches the network."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import changelog_fragments as cf  # noqa: E402
import release_notes as rn  # noqa: E402

GIT_ID = ["-c", "user.name=Changelog Test", "-c", "user.email=changelog@example.invalid",
          "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", "-c", "init.defaultBranch=main"]

HEAD = """# Changelog

Intro text.

## Unreleased

"""
OLD = """## v0.1.0 (2026-01-02)

- **The first entry.** It shipped
  in the first version.
"""


def git(cwd, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    r = subprocess.run(["git", *GIT_ID, *args], cwd=str(cwd), capture_output=True, text=True, env=env)
    assert r.returncode == 0, f"git {args}: {r.stderr}"
    return r.stdout.strip()


def write(repo: Path, rel: str, text: str) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def commit(repo: Path, msg: str, *rels: str) -> str:
    git(repo, "add", "-A", *rels) if rels else git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


def entry(title: str, more: str = "") -> str:
    return f"- **{title}.** What changes{(chr(10) + '  ' + more) if more else ''}."


@pytest.fixture
def repo(tmp_path):
    """A repository with CHANGELOG.md (two entries under Unreleased from
    before changelog.d/, and a v0.1.0 section) and changelog.d/README.md."""
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q")
    unreleased = (f"{cf.POINTER}\n\nThe entries below came before `changelog.d/`.\n\n"
                  f"{entry('Legacy two', 'on two lines')}\n{entry('Legacy one')}\n\n")
    write(r, "CHANGELOG.md", HEAD + unreleased + OLD)
    write(r, "changelog.d/README.md", "# Changelog entries\n\nThe form.\n")
    commit(r, "The start (#1)")
    return r


def section(text: str, heading: str) -> str:
    lines = text.split("\n")
    i = next(n for n, ln in enumerate(lines) if ln.startswith(heading))
    j = next((n for n in range(i + 1, len(lines)) if lines[n].startswith("## ")), len(lines))
    return "\n".join(lines[i + 1:j])


def titles(text: str) -> list[str]:
    return [ln.split("**")[1].rstrip(".") for ln in text.splitlines() if ln.startswith("- **")]


# ── the form ─────────────────────────────────────────────────────────

def test_a_fragment_holds_one_or_more_entries_with_their_lines():
    text = ("- **One.** First line\n  second line\n\n  a second paragraph\n"
            "  - a sub-point\n- **Two.** Alone\n\n\n")
    assert cf.parse_entries(text, "x.md") == [
        "- **One.** First line\n  second line\n\n  a second paragraph\n  - a sub-point",
        "- **Two.** Alone"]
    assert cf.parse_entries("﻿\n- **Bom.** ok\r\n", "x.md") == ["- **Bom.** ok"]


@pytest.mark.parametrize("text,needle", [
    ("", "no entry"),
    ("\n\n", "no entry"),
    ("## Added\n- **X.** y\n", "line 1: not part of an entry (a fragment holds entries only"),
    ("Some prose\n- **X.** y\n", "line 1: not part of an entry"),
    ("  indented first\n", "line 1: indented text before the first entry"),
    ("* **X.** y\n", 'line 1: not part of an entry (start it with "- ")'),
    ("- **X.** y\n-\n", "line 2: an entry with no text"),
    ("- **X.** y\n\nTrailing prose\n", "line 3: not part of an entry"),
])
def test_a_malformed_fragment_is_named_with_its_line(text, needle):
    with pytest.raises(cf.FragmentError) as e:
        cf.parse_entries(text, "changelog.d/bad.md")
    assert any(p.startswith("changelog.d/bad.md: ") and needle in p for p in e.value.problems), \
        e.value.problems


def test_every_malformed_fragment_is_named_and_the_fold_changes_nothing(repo):
    write(repo, "changelog.d/good.md", entry("Good") + "\n")
    write(repo, "changelog.d/heading.md", "# A heading\n")
    write(repo, "changelog.d/empty.md", "")
    write(repo, "changelog.d/Bad Name.md", entry("Spaces") + "\n")
    write(repo, "changelog.d/notes.txt", entry("Text") + "\n")
    (repo / "changelog.d" / "binary.md").write_bytes(b"- \xff\xfe\n")
    (repo / "changelog.d" / "sub.md").mkdir()
    before = (repo / "CHANGELOG.md").read_text()
    with pytest.raises(cf.FragmentError) as e:
        cf.fold(repo, "v0.2.0", "2026-02-03")
    text = "\n".join(e.value.problems)
    for name in ("Bad Name.md", "notes.txt", "sub.md"):
        assert f"changelog.d/{name}: " in text, text
    assert (repo / "CHANGELOG.md").read_text() == before
    assert (repo / "changelog.d" / "good.md").exists()
    # With the names fixed, the parse errors are named, each one.
    (repo / "changelog.d" / "Bad Name.md").unlink()
    (repo / "changelog.d" / "notes.txt").unlink()
    (repo / "changelog.d" / "sub.md").rmdir()
    r = subprocess.run([sys.executable, str(REPO / "scripts" / "changelog_fragments.py"),
                        "--repo", str(repo), "check"], capture_output=True, text=True)
    assert r.returncode == 1
    for name in ("heading.md: line 1", "empty.md: no entry", "binary.md: not UTF-8"):
        assert f"changelog.d/{name}" in r.stderr, r.stderr
    assert "good.md" not in r.stderr
    assert (repo / "CHANGELOG.md").read_text() == before


def test_prose_under_unreleased_the_fold_would_drop_is_refused(repo):
    text = (repo / "CHANGELOG.md").read_text().replace(
        "The entries below", "### Upgrade\n\nRun the root step.\n\nThe entries below")
    (repo / "CHANGELOG.md").write_text(text)
    with pytest.raises(cf.FragmentError) as e:
        cf.fold(repo, "v0.2.0", "2026-02-03")
    assert "'### Upgrade'" in str(e.value) and "move it into a fragment" in str(e.value)
    assert (repo / "CHANGELOG.md").read_text() == text


# ── the order ────────────────────────────────────────────────────────

def test_the_order_is_merge_order_newest_first_and_stable(repo):
    write(repo, "changelog.d/zeta.md", entry("Zeta") + "\n")
    commit(repo, "Zeta (#2)")
    write(repo, "changelog.d/alpha.md", entry("Alpha") + "\n" + entry("Alpha second") + "\n")
    commit(repo, "Alpha (#3)")
    write(repo, "changelog.d/mid-b.md", entry("Mid B") + "\n")
    write(repo, "changelog.d/mid-a.md", entry("Mid A") + "\n")
    commit(repo, "Two at once (#4)")
    write(repo, "changelog.d/local.md", entry("Local") + "\n")
    # A file touched later keeps the place of the commit that added it.
    write(repo, "changelog.d/zeta.md", entry("Zeta", "edited") + "\n")
    want = ["Local", "Mid A", "Mid B", "Alpha", "Alpha second", "Zeta",
            "Legacy two", "Legacy one"]
    got = [titles(i["text"])[0] for i in cf.unreleased(repo)]
    assert got == want
    os.utime(repo / "changelog.d" / "alpha.md", (1, 1))
    assert [titles(i["text"])[0] for i in cf.unreleased(repo)] == want
    r = subprocess.run([sys.executable, str(REPO / "scripts" / "changelog_fragments.py"),
                        "--repo", str(repo), "list"], capture_output=True, text=True)
    assert r.returncode == 0 and titles(r.stdout) == want
    assert (repo / "changelog.d" / "local.md").exists(), "list changes nothing"
    cf.fold(repo, "v0.2.0", "2026-02-03")
    assert titles(section((repo / "CHANGELOG.md").read_text(), "## v0.2.0")) == want


def test_outside_a_repository_the_fragments_go_by_name(tmp_path):
    write(tmp_path, "CHANGELOG.md", HEAD + OLD)
    for name in ("b.md", "a.md", "c.md"):
        write(tmp_path, f"changelog.d/{name}", entry(name[0].upper()) + "\n")
    assert [titles(i["text"])[0] for i in cf.unreleased(tmp_path)] == ["A", "B", "C"]


# ── the fold ─────────────────────────────────────────────────────────

def test_the_fold_moves_every_entry_once_under_the_version(repo):
    write(repo, "changelog.d/one.md", entry("New one") + "\n")
    write(repo, "changelog.d/two.md", entry("New two") + "\n" + entry("Legacy one") + "\n")
    write(repo, "changelog.d/three.md", entry("New one") + "\n")
    commit(repo, "Fragments (#5)")
    r = cf.fold(repo, "v0.2.0", "2026-02-03")
    text = (repo / "CHANGELOG.md").read_text()
    new = section(text, "## v0.2.0 (2026-02-03)")
    assert sorted(titles(new)) == sorted(["New one", "New two", "Legacy one", "Legacy two"])
    for t in ("New one", "New two", "Legacy one", "Legacy two"):
        assert text.count(f"**{t}.**") == 1, t
    assert "  on two lines" in new, "an entry keeps its lines"
    assert section(text, "## Unreleased").strip() == cf.POINTER
    assert section(text, "## v0.1.0") == section(HEAD + OLD, "## v0.1.0"), "older sections stay"
    assert text.startswith(HEAD.rstrip("\n")) and text.index("## v0.2.0") < text.index("## v0.1.0")
    assert sorted(p.name for p in (repo / "changelog.d").iterdir()) == ["README.md"]
    assert r["entries"] == 4 and len(r["removed"]) == 3


def test_a_second_fold_changes_nothing(repo):
    write(repo, "changelog.d/one.md", entry("New one") + "\n")
    commit(repo, "One (#6)")
    cf.fold(repo, "v0.2.0", "2026-02-03")
    once = (repo / "CHANGELOG.md").read_bytes()
    assert cf.fold(repo, "v0.2.0", "2026-02-03")["changed"] is False
    assert cf.fold(repo, "v0.2.0", "2026-03-04")["changed"] is False
    assert (repo / "CHANGELOG.md").read_bytes() == once
    assert cf.unreleased(repo) == []
    r = subprocess.run([sys.executable, str(REPO / "scripts" / "changelog_fragments.py"),
                        "--repo", str(repo), "fold", "--version", "v0.2.0"], capture_output=True, text=True)
    assert r.returncode == 0 and "nothing to fold" in r.stdout
    assert (repo / "CHANGELOG.md").read_bytes() == once


def test_a_fold_cut_short_before_the_files_went_is_finished_without_a_repeat(repo):
    write(repo, "changelog.d/one.md", entry("New one") + "\n")
    commit(repo, "One (#6)")
    cf.fold(repo, "v0.2.0", "2026-02-03")
    once = (repo / "CHANGELOG.md").read_text()
    git(repo, "checkout", "HEAD", "--", "changelog.d/one.md")
    write(repo, "changelog.d/late.md", entry("Late") + "\n")
    cf.fold(repo, "v0.2.0", "2026-02-03")
    text = (repo / "CHANGELOG.md").read_text()
    assert text.count("**New one.**") == 1 and text.count("**Late.**") == 1
    assert titles(section(text, "## v0.2.0")) == ["Late"] + titles(section(once, "## v0.2.0"))
    assert sorted(p.name for p in (repo / "changelog.d").iterdir()) == ["README.md"]


def test_the_fold_refuses_a_released_version_and_a_bad_name(repo):
    write(repo, "changelog.d/one.md", entry("New one") + "\n")
    git(repo, "tag", "-a", "-m", "v0.2.0", "v0.2.0")
    with pytest.raises(cf.FragmentError, match="already released"):
        cf.fold(repo, "v0.2.0", "2026-02-03")
    with pytest.raises(cf.FragmentError, match="not a version"):
        cf.fold(repo, "0.3", "2026-02-03")
    assert (repo / "changelog.d" / "one.md").exists()


def test_the_repository_itself_holds_fragments_that_parse():
    assert (REPO / "changelog.d" / "README.md").exists()
    cf.read_fragments(REPO)
    text = (REPO / "CHANGELOG.md").read_text()
    assert cf.POINTER in section(text, "## Unreleased"), "Unreleased points at changelog.d/"
    _, lines, _ = cf.split_changelog(text)
    cf.section_entries(lines, cf.UNRELEASED, strict=True)
    cut = (REPO / "scripts" / "cut-tag.sh").read_text()
    assert "changelog_fragments.py fold --version" in cut


# ── the pull request lint ────────────────────────────────────────────

def lint(repo, base, head, branch="feature/x"):
    return cf.lint(repo, base, head, branch)


def test_the_lint_fails_an_entry_added_under_unreleased_and_names_the_fragment(repo):
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "feature/x")
    text = (repo / "CHANGELOG.md").read_text().replace(
        "- **Legacy two", entry("Direct") + "\n- **Legacy two")
    (repo / "CHANGELOG.md").write_text(text)
    head = commit(repo, "Direct entry")
    problems, _ = lint(repo, base, head)
    assert problems and "adds or changes 1 entry under '## Unreleased'" in problems[0]
    assert "changelog.d/feature-x.md" in problems[0]
    assert "git checkout origin/main -- CHANGELOG.md" in problems[0]
    assert any("**Direct.**" in p for p in problems[1:])
    r = subprocess.run([sys.executable, str(REPO / "scripts" / "changelog_fragments.py"),
                        "--repo", str(repo), "lint", "--base", base, "--head", head,
                        "--branch", "feature/x"], capture_output=True, text=True)
    assert r.returncode == 1 and "add" in r.stderr and "changelog.d/feature-x.md" in r.stderr


def test_the_lint_fails_an_edited_entry_and_a_malformed_fragment(repo):
    base = git(repo, "rev-parse", "HEAD")
    text = (repo / "CHANGELOG.md").read_text().replace("on two lines", "on two lines, edited")
    (repo / "CHANGELOG.md").write_text(text)
    write(repo, "changelog.d/broken.md", "Not an entry\n")
    head = commit(repo, "Edit and a broken fragment")
    problems, _ = lint(repo, base, head)
    joined = "\n".join(problems)
    assert "adds or changes 1 entry" in joined and "Legacy two" in joined
    assert "changelog.d/broken.md: line 1" in joined


def test_the_lint_passes_a_fragment_a_fold_and_an_unrelated_edit(repo):
    base = git(repo, "rev-parse", "HEAD")
    write(repo, "changelog.d/feature-x.md", entry("By fragment") + "\n")
    head = commit(repo, "A fragment")
    assert lint(repo, base, head) == ([], [])
    # An older section may be corrected; only Unreleased is held.
    text = (repo / "CHANGELOG.md").read_text().replace("in the first version", "in v0.1.0")
    (repo / "CHANGELOG.md").write_text(text)
    head = commit(repo, "Fix an old entry")
    assert lint(repo, base, head)[0] == []
    # The fold: every entry leaves Unreleased for the new section.
    cf.fold(repo, "v0.2.0", "2026-02-03")
    head = commit(repo, "Fold v0.2.0 #minor")
    problems, notes = lint(repo, base, head)
    assert problems == [] and notes == []


def test_a_branch_cut_before_changelog_d_is_not_held_to_it(tmp_path):
    r = tmp_path / "old"
    r.mkdir()
    git(r, "init", "-q")
    write(r, "CHANGELOG.md", HEAD + entry("Old style") + "\n\n" + OLD)
    base = commit(r, "Before fragments")
    git(r, "checkout", "-q", "-b", "in-flight")
    text = (r / "CHANGELOG.md").read_text().replace("- **Old style", entry("In flight") + "\n- **Old style")
    (r / "CHANGELOG.md").write_text(text)
    head = commit(r, "An in-flight entry")
    git(r, "checkout", "-q", "main")
    write(r, "changelog.d/README.md", "# Changelog entries\n")
    main = commit(r, "Fragments arrive")
    problems, notes = cf.lint(r, main, head, "in-flight")
    assert problems == [] and "before changelog.d/ existed" in notes[0]
    # Once it merges main again it is held to the rule.
    git(r, "checkout", "-q", "in-flight")
    git(r, "merge", "-q", "--no-edit", "main")
    head = git(r, "rev-parse", "HEAD")
    problems, _ = cf.lint(r, main, head, "in-flight")
    assert problems and "changelog.d/in-flight.md" in problems[0]


# ── a release's notes ────────────────────────────────────────────────

def test_a_release_lists_the_entries_its_range_added(repo, capsys):
    git(repo, "tag", "-a", "-m", "v0.1.0", "v0.1.0")
    write(repo, "changelog.d/first.md", entry("First") + "\n")
    commit(repo, "The first change (#7)")
    write(repo, "changelog.d/second.md", entry("Second", "two lines") + "\n" + entry("Second b") + "\n")
    write(repo, "changelog.d/first.md", entry("First", "edited after") + "\n")
    commit(repo, "The second change (#8)")
    write(repo, "changelog.d/broken.md", "# heading\n")
    commit(repo, "A direct commit")
    git(repo, "tag", "-a", "-m", "v0.1.1", "v0.1.1")
    assert rn.main(["v0.1.0..v0.1.1", "--repo", str(repo), "--json"]) == 0
    out = capsys.readouterr()
    doc = json.loads(out.out)
    got = [(titles(e["text"])[0], e["pr"], e["file"]) for e in doc["entries"]]
    assert got == [("First", 7, "changelog.d/first.md"), ("Second", 8, "changelog.d/second.md"),
                   ("Second b", 8, "changelog.d/second.md")]
    assert "edited after" in doc["entries"][0]["text"], "read as it stands at the tag"
    assert "changelog.d/broken.md: left out" in out.err
    assert rn.main(["v0.1.0..v0.1.1", "--repo", str(repo), "--github-repo", "o/n"]) == 0
    md = capsys.readouterr().out
    assert md.index("## What changed") < md.index("## Changes since v0.1.0")
    assert "  two lines. ([#8](https://github.com/o/n/pull/8))" in md
    parsed = rn.parse_markdown(md)
    assert [c["subject"] for c in parsed["changes"]] == [
        "The first change", "The second change", "A direct commit"], "the updater skips the entries"


def test_a_release_whose_range_holds_the_fold_keeps_the_entries(repo, capsys):
    git(repo, "tag", "-a", "-m", "v0.1.0", "v0.1.0")
    write(repo, "changelog.d/first.md", entry("First") + "\n")
    commit(repo, "The first change (#7)")
    cf.fold(repo, "v0.2.0", "2026-02-03")
    commit(repo, "Fold v0.2.0 (#9)")
    git(repo, "tag", "-a", "-m", "v0.2.0", "v0.2.0")
    assert rn.main(["v0.1.0..v0.2.0", "--repo", str(repo), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert [titles(e["text"])[0] for e in doc["entries"]] == ["First"]


def test_the_release_notes_stand_when_the_changelog_module_fails(repo, monkeypatch, capsys):
    git(repo, "tag", "-a", "-m", "v0.1.0", "v0.1.0")
    notes = rn.collect(repo, "v0.1.0")
    monkeypatch.setattr(rn, "__file__", str(repo / "nowhere" / "release_notes.py"))
    warned = []
    assert rn.release_entries(repo, notes, warn=warned.append) == []
    assert warned and "left out" in warned[0]
