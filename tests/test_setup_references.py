#!/usr/bin/env python3
"""Every pointer into docs/SETUP.md names an appendix that exists.

docs/SETUP.md is reference material with named appendices, and the skill, the
doctor's fix texts, the docs and the code point into it by heading:
`docs/SETUP.md "Heading"`, `docs/SETUP.md 'Heading'` (inside a Python string) or
`docs/SETUP.md#slug`. A heading renamed without its pointers leaves a reader
with nothing to open, so this test slugs the headings the way GitHub does
and checks every pointer in the tree against them. Step numbers were the
old scheme; none may remain where this tree points into docs/SETUP.md.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import bot_source  # noqa: E402  (the bot's source, its parts included)

REPO = Path(__file__).resolve().parent.parent
SETUP = REPO / "docs/SETUP.md"
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", "worktrees"}
TEXT_SUFFIXES = {".md", ".py", ".sh", ".txt", ".json", ".yml", ".yaml", ".example", ".toml", ".cfg", ""}

# A pointer is docs/SETUP.md, a separator, then the quoted name; a quote with
# no separator closes a string literal around the file name. A pointer
# may wrap onto the next line of a paragraph or a comment, and a
# double-quoted name may hold an apostrophe, so the text is joined on
# line breaks (dropping a comment marker) before the match.
QUOTED = re.compile(r"SETUP\.md[ ,:;(]{1,3}(?:\"([^\"]{1,80})\"|'([^']{1,80})')")
JOIN = re.compile(r"\n[ \t]*(?:#[ \t]*)?")
ANCHOR = re.compile(r"SETUP\.md#([A-Za-z0-9_-]+)")
INTERNAL_ANCHOR = re.compile(r"\]\(#([A-Za-z0-9_-]+)\)")
STEP_NUMBER = re.compile(r"SETUP\.md\)?,?\s+(?:[Ss]teps?\s*\d|\d[A-Za-z]?(?:\.\d)?\b)")
# Where the old step numbers lived, and the top-level files that point
# into docs/SETUP.md. scripts/install/setup.sh is held by its own work and is not listed. The
# fresh-install test keeps old step strings as the list of what the
# doctor must no longer say.
OWNED = ("docs/SETUP.md", ".claude", "scripts", "docs", "preprocessor", "deploy", "skills", "tests",
         "README.md", ".env.example", "scripts/install/user_init.py", "scripts/install/setup-ea-user-macos.sh",
         "scripts/install/setup-ea-user.sh")
STEP_EXEMPT = {"tests/test_fresh_install_path.py"}


def quoted_pointers(text: str) -> list[str]:
    joined = JOIN.sub(" ", text)
    return [" ".join((a or b).split()) for a, b in QUOTED.findall(joined)]


def github_slug(heading: str) -> str:
    text = heading.strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def headings() -> tuple[set[str], set[str]]:
    names, slugs = set(), set()
    in_fence = False
    for line in SETUP.read_text().splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not line.startswith("#"):
            continue
        name = line.lstrip("#").strip()
        names.add(name)
        slugs.add(github_slug(name))
    return names, slugs


def tree_files() -> list[Path]:
    r = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z"], capture_output=True)
    if r.returncode == 0 and r.stdout:
        return [REPO / p for p in r.stdout.decode().split("\0") if p]
    out = []
    for root, dirs, files in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        out.extend(Path(root) / f for f in files)
    return out


def _text(p: Path) -> str:
    # The changelog and its entries in changelog.d/ quote headings as they
    # were when each entry was written.
    if p.suffix not in TEXT_SUFFIXES or p.name in (Path(__file__).name, "CHANGELOG.md") \
            or "changelog.d" in p.parts:
        return ""
    try:
        return p.read_text(errors="ignore")
    except (OSError, UnicodeDecodeError):
        return ""


def test_setup_md_has_the_named_appendices():
    names, _ = headings()
    for must in ("Prerequisites", "Choose a mode", "Microsoft Graph app registration",
                 "Google OAuth app", "The EA-Managed calendar", "Web chat", "Slack",
                 "The service account", "Services", "Cron schedule", "Hardening", "Config files",
                 "Docker", "macOS notes", "Troubleshooting and the doctor's checks",
                 "The install overlay", "The deferred-send signing key", "Phone push"):
        assert must in names, must
    text = SETUP.read_text()
    assert "## Step " not in text and "### Step " not in text, "docs/SETUP.md is reference, not steps"
    assert "READ FIRST" not in text, "the agent invariants live in the setup skill"
    assert "./install.sh" in text.split("\n## ", 1)[0], "the opening names the installer"


def test_every_pointer_into_setup_md_names_a_heading():
    names, slugs = headings()
    missing = []
    for p in tree_files():
        text = _text(p)
        if not text or "docs/SETUP.md" not in text:
            continue
        rel = p.relative_to(REPO)
        for name in quoted_pointers(text):
            if name not in names:
                missing.append(f"{rel}: docs/SETUP.md \"{name}\"")
        for slug in ANCHOR.findall(text):
            if slug not in slugs:
                missing.append(f"{rel}: docs/SETUP.md#{slug}")
    assert not missing, "\n".join(missing)


def test_setup_md_internal_anchors_resolve():
    _, slugs = headings()
    bad = [s for s in INTERNAL_ANCHOR.findall(SETUP.read_text()) if s not in slugs]
    assert not bad, bad


def test_no_step_numbers_remain_where_this_tree_points_into_setup_md():
    stale = []
    for p in tree_files():
        rel = str(p.relative_to(REPO))
        if not rel.startswith(OWNED) or rel in STEP_EXEMPT:
            continue
        text = _text(p)
        for m in STEP_NUMBER.finditer(text):
            stale.append(f"{rel}: {m.group(0)!r}")
    assert not stale, "\n".join(stale)


def test_the_skill_points_into_setup_md_by_heading_only():
    names, _ = headings()
    skill = (REPO / ".claude" / "skills" / "setup" / "SKILL.md").read_text()
    pointers = quoted_pointers(skill)
    assert len(pointers) >= 10, "the skill links each step's background"
    assert all(name in names for name in pointers), [n for n in pointers if n not in names]
    assert "Read first: the invariants" in skill and "EA_ISOLATION_MODE" in skill
    assert "## 9. First week" in skill
    for must in ("onboarding.py ask --count 3", 'onboarding.py answer --id <id> --text "<their words>"',
                 "AskUserQuestion", "one more question each day for a week"):
        assert must in skill, must
    # 450: section 6 asks for the web chat first, with its host, login and serve line.
    # 485: every section opens with its Why, and section 4 signs in Google Drive.
    # 499: section 5b asks Claude or Codex, and 7b, the owner's own model, is skipped unless asked.
    assert len(skill.splitlines()) <= 499, "the skill stays under 500 lines"
    for text, name in ((skill, "SKILL.md"), (SETUP.read_text(), "docs/SETUP.md")):
        assert chr(0x2014) not in text, f"em-dash in {name}"


def test_the_front_docs_agree_with_the_code():
    """Platforms, defaults, the sudoers rule and the contributor steps say
    what the installers and the tests do."""
    readme = (REPO / "README.md").read_text()
    assert "(or WSL2)" not in readme and readme.count("WSL2 is untested") >= 1
    setup = SETUP.read_text()
    assert "an absent `chat` block means Slack" in setup and "means `assistant`" in setup
    changelog = (REPO / "CHANGELOG.md").read_text()
    assert "allows exactly" not in changelog and "NOPASSWD: ALL" in changelog
    assert "ALL=(ea-bot) NOPASSWD: ALL" in (REPO / "scripts/install/setup-ea-user.sh").read_text().replace("$REAL_USER ", "")
    contributing = (REPO / "CONTRIBUTING.md").read_text()
    assert "Fork the repository" in contributing and "pytest -q tests`" not in contributing
    assert "tests/run_wall.py" in contributing and "core.hooksPath .githooks" in contributing


def test_the_it_request_states_no_model_account_as_fact():
    """A reader sends this page to their IT group, so which model reads
    their mail, and whose account pays for it, is theirs to fill in."""
    text = (REPO / "docs/it-request.md").read_text()
    assert re.search(r"`<[^`>]*(?:Claude|Codex)[^`>]*account>`", text)
    fixed = re.sub(r"<[^>]*>", "", text)
    for named in (r"\bCU\b", r"\bUniversity of\b", r"\bChatGPT\b", r"\bCodex\b", r"\bOpenAI\b",
                  r"\bClaude\b", r"\bEdu\b", r"\bsubscription\b"):
        assert not re.search(named, fixed), named


def test_common_failures_cover_the_first_install_snags():
    text = SETUP.read_text()
    failures = text[text.index("### Common failures"):text.index("### Python packages in three places")]
    for must in ("The Claude login fails or has expired", "setup-token", "AADSTS65001", "AADSTS90094",
                 "docs/it-request.md", "externally-managed-environment", "newer than 3.14",
                 "No sudo rights", "No Graph sign-in yet. Sign in yourself"):
        assert must in failures, must
    assert "No Graph sign-in yet. Sign in yourself" in (REPO / "scripts/install/setup.sh").read_text()


def test_connectors_are_the_claude_ai_account_ones_the_allowlists_grant():
    """The lanes grant mcp__claude_ai_* tools: claude.ai account connectors,
    enabled in claude.ai, never servers `claude mcp add` makes (whose flag
    is --transport, not --type)."""
    lanes = (REPO / "run-agent.sh").read_text() + bot_source.text()
    assert "mcp__claude_ai_Gmail__" in lanes and "mcp__claude_ai_Google_Calendar__" in lanes
    stale = []
    for p in tree_files():
        text = _text(p)
        if "mcp add" in text and "--type http" in text:
            stale.append(str(p.relative_to(REPO)))
        if "gmail.mcp.claude.com" in text or "gcal.mcp.claude.com" in text:
            stale.append(str(p.relative_to(REPO)))
    assert not stale, stale
    skill = (REPO / ".claude" / "skills" / "setup" / "SKILL.md").read_text()
    assert "Settings > Connectors" in skill and "claude mcp list" in skill


def test_the_skill_runs_nothing_that_reads_the_terminal():
    """Claude Code's Bash tool has no terminal. The skill gives scripts/install/user_init.py
    its answers in a file, lets scripts/install/setup.sh run non-interactive, and hands the
    steps that need a password, a browser or a login to the user with the
    `!` prefix, each followed by a read-only check."""
    skill = (REPO / ".claude" / "skills" / "setup" / "SKILL.md").read_text()
    assert "## How the commands run" in skill and "AskUserQuestion is multiple choice" in skill
    assert '"Other"' in skill
    for m in re.finditer(r"user_init\.py[^`]*", skill):
        assert "--answers" in m.group(0) or m.group(0).strip() == "user_init.py", m.group(0)
    # A `!` command has no terminal: only the Graph sign-in, which prints a
    # link and waits, is typed there; what reads the keyboard (sudo, the
    # pasted Google address, ea-bot's full-screen login) goes to the second
    # terminal.
    assert "! python3 preprocessor/graph_client.py" in skill
    assert "sudo: A terminal is required to authenticate" in skill
    assert "! sudo" not in skill and "! cd /" not in skill
    for typed in ("`python3 preprocessor/google_calendar_client.py --setup`",
                  "`sudo bash deploy/apply-host.sh`"):
        assert typed in skill, typed
        line_start = skill.rfind("\n\n", 0, skill.index(typed))
        assert "second" in skill[line_start:skill.index(typed)], f"{typed} is not a second-terminal step"
    # On macOS too the root scripts are the one root step's, not typed steps.
    for gone in ("`sudo ./scripts/install/setup-ea-user-macos.sh`",
                 "`sudo bash deploy/macos/install-services.sh`",
                 "`sudo bash deploy/enable-mail-mediation.sh`"):
        assert gone not in skill, gone
    for check in ("list-mail --folder inbox --top 1", "google_calendar_client.py --test",
                  "id ea-bot && test -L ~/.ea", "boundary-audit.py --dry-run"):
        assert check in skill, check
    # the skill lets scripts/install/setup.sh copy the templates before anything writes config
    sec1 = skill[skill.index("## 1. Mode"):skill.index("## 2. Identity")]
    assert "./scripts/install/setup.sh --profile <name>" in sec1
    assert "mkdir -p ~/.ea" not in skill


# ── no step has root or the owner run a file in ea-bot's home ─────────
RESIDENT_HOME = re.compile(r"(?:/home|/Users)/ea-bot(?:/|\b)")
AS_RESIDENT = re.compile(r"\bsudo\s+(?:-n\s+)?-u\s+ea-bot\b")
RUNNERS = re.compile(r"(?:.*/)?(?:python[\d.]*|pip[\d.]*|bash|sh|zsh|node|perl|source|\.)$")
# What a step may call from inside a folder of that home: these read, copy
# and move entries, and run none.
FILE_TOOLS = {"[", "echo", "exit", "rm", "cp", "mv", "if", "then", "fi", "(", ")", "cd"}


def _shell_blocks(text: str) -> list[list[str]]:
    """The command lines of each fenced bash block of a doc, continuation
    lines joined, comments dropped."""
    out = []
    for block in re.findall(r"```(?:bash|sh|shell)\n(.*?)```", text, re.S):
        lines = (line.strip() for line in block.replace("\\\n", " ").splitlines())
        out.append([line for line in lines if line and not line.startswith("#")])
    return out


def _runs_in_the_assistants_home(lines: list[str]) -> list[str]:
    """The lines of one block that have root or the owner run a file in
    ea-bot's home: named as the program, handed to an interpreter or a
    shell, a venv or pip step on a path there, or any program that is no
    file tool after a `cd` into that home."""
    bad, inside = [], False
    for line in lines:
        if AS_RESIDENT.search(line):
            continue
        for cmd in re.split(r"&&|\|\||;|\|", re.sub(r"\s#.*$", "", line)):
            words = [w.strip("\"'") for w in cmd.split()]
            while words and (words[0] in ("sudo", "env", "exec", "if", "then")
                             or (words[0].startswith("-") and len(words) > 1)
                             or re.match(r"\w+=", words[0])):
                words = words[1:]
            if not words:
                continue
            program, args = words[0], words[1:]
            if program == "cd":
                inside = any(RESIDENT_HOME.match(w) for w in args)
                continue
            script = next((w for w in args if not w.startswith("-")), "")
            module = args[1] if args[:1] == ["-m"] and len(args) > 1 else ""
            if (RESIDENT_HOME.match(program)
                    or (RUNNERS.match(program) and RESIDENT_HOME.match(script))
                    or (module in ("venv", "pip", "ensurepip")
                        and any(RESIDENT_HOME.search(w) for w in args))
                    or (inside and program not in FILE_TOOLS)):
                bad.append(line)
        if line == ")":
            inside = False
    return bad


def test_no_setup_step_runs_a_file_in_the_assistants_home_as_root_or_the_owner():
    """ea-bot holds its home, so a path under it can lead to a file of its
    choosing by the time a command runs. SETUP.md has such a file run only
    as ea-bot (`sudo -u ea-bot`)."""
    bad = [line for block in _shell_blocks(SETUP.read_text())
           for line in _runs_in_the_assistants_home(block)]
    assert not bad, bad


@pytest.mark.parametrize("block", [
    ["/home/ea-bot/ea-system/.venv/bin/pip install x"],
    ["sudo python3 -m venv /home/ea-bot/ea-system/.venv"],
    ["python3 /home/ea-bot/ea-system/preprocessor/x.py"],
    ["sudo bash /home/ea-bot/ea-system/x.sh"],
    ["true && . /Users/ea-bot/x.sh"],
    ["(", "cd -P /home/ea-bot/ea-system || exit 1", "./.venv/bin/python3 -m pip install x", ")"],
    ["(", "cd -P /home/ea-bot/ea-system || exit 1", "/usr/bin/python3 -m venv .venv || exit 1", ")"],
])
def test_the_guard_sees_each_way_to_run_a_file_there(block):
    assert _runs_in_the_assistants_home(block)
    assert not _runs_in_the_assistants_home(["sudo -u ea-bot " + line for line in block[:1]
                                             if not line.startswith("(")])


def _venv_step() -> str:
    text = SETUP.read_text()
    start = text.index("# 2. ea-bot's project venv")
    block = text[text.index("\n(\n", start) + 1:]
    return block[:block.index("\n)\n") + 3]


def _run_venv_step(tmp_path, tree: Path, swap: str = "", cwd=None):
    """The step's own text, on a scratch tree in place of ea-bot's copy.
    The system Python is a stand-in that makes a real venv (with no pip in
    it) and puts a pip there that records what ran, from where. With
    `swap`, the copy is renamed aside and `swap` put at its name while the
    venv is filled, as the holder of the folder above can do."""
    log, home, tmp = tmp_path / "ran.log", tmp_path / "home", tmp_path / "tmp"
    (home / "ea-system").mkdir(parents=True, exist_ok=True)
    (home / "ea-system" / "requirements.txt").write_text("")
    tmp.mkdir(exist_ok=True)
    pip = tmp_path / "pip.py"
    pip.write_text(
        "import os, sys\n"
        f"open({str(log)!r}, 'a').write(' '.join(['pip', *sys.argv[1:], 'in', sys.prefix]) + '\\n')\n"
        "script = os.path.join(sys.prefix, 'bin', 'some-tool')\n"
        "open(script, 'w').write('#!' + sys.executable + '\\n')\n"
        "os.chmod(script, 0o755)\n"
        f"tree, swap = {str(tree)!r}, {swap!r}\n"
        "if swap:\n"
        "    os.rename(tree, tree + '.aside')\n"
        "    os.rename(swap, tree)\n")
    fake = tmp_path / "fake-python3"
    fake.write_text(f'#!/bin/bash\necho "python3 $1 $2 in $3" >> "{log}"\n'
                    f'"{sys.executable}" -m venv --without-pip "$3" || exit 1\n'
                    f'cp "{pip}" "$(echo "$3"/lib/python*/site-packages)/pip.py"\n')
    fake.chmod(0o755)
    step = _venv_step()
    assert "sudo" not in step and step.count("py=/usr/bin/python3 ") == 1
    step = step.replace("/home/ea-bot/ea-system", str(tree)).replace("py=/usr/bin/python3 ", f"py={fake} ")
    r = subprocess.run(["bash", "-c", step], capture_output=True, text=True, timeout=120, cwd=cwd,
                       env={**os.environ, "HOME": str(home), "TMPDIR": str(tmp)})
    assert not list(tmp.iterdir())  # the folder it was made in is gone
    return r, (log.read_text().splitlines() if log.exists() else [])


def _is_a_whole_venv(venv: Path) -> bool:
    out = subprocess.run([str(venv / "bin" / "python3"), "-c", "import sys; print(sys.prefix)"],
                         capture_output=True, text=True, timeout=60).stdout.strip()
    return out == str(venv) and not (venv / "bin" / "some-tool").exists()


def test_the_venv_step_fills_the_copy_and_runs_again(tmp_path):
    tree = (tmp_path / "copy").resolve()
    tree.mkdir(mode=0o755)
    for _ in range(2):
        r, ran = _run_venv_step(tmp_path, tree)
        assert r.returncode == 0, r.stderr
        assert sorted(p.name for p in tree.iterdir()) == [".venv"]
        assert _is_a_whole_venv(tree / ".venv")
        assert (tree / ".venv").stat().st_mode & 0o777 == 0o755
    # nothing ran from the copy, the interpreter's own folder included
    assert len(ran) == 4 and not [line for line in ran if str(tree) in line], ran


def test_the_venv_step_runs_nothing_that_is_put_in_the_copys_place(tmp_path):
    """The folder above the copy is ea-bot's: it can put another tree at the
    copy's name at any moment of the step. None of that tree is run."""
    tree = (tmp_path / "copy").resolve()
    tree.mkdir(mode=0o755)
    planted, ran_planted = tmp_path / "planted", tmp_path / "planted-ran"
    bindir = planted / ".venv" / "bin"
    bindir.mkdir(parents=True)
    for name in ("python3", "python", "pip"):
        (bindir / name).write_text(f'#!/bin/bash\necho "$0 $*" >> "{ran_planted}"\n')
        (bindir / name).chmod(0o755)
    planted.chmod(0o755)
    r, ran = _run_venv_step(tmp_path, tree, swap=str(planted))
    assert (tmp_path / "copy.aside").is_dir()  # the swap took place
    assert not ran_planted.exists(), ran_planted.read_text()
    assert not [line for line in ran if str(tree) in line], ran


def test_the_venv_step_runs_nothing_from_the_folder_it_is_started_in(tmp_path):
    """`python3 -m venv` takes a venv.py of the current folder first."""
    tree, start = (tmp_path / "copy").resolve(), tmp_path / "start"
    tree.mkdir(mode=0o755)
    start.mkdir()
    planted_ran = tmp_path / "planted-ran"
    for name in ("venv", "pip"):
        (start / f"{name}.py").write_text(f"open({str(planted_ran)!r}, 'a').write('{name}')\n")
    r, _ = _run_venv_step(tmp_path, tree, cwd=start)
    assert r.returncode == 0, r.stderr
    assert not planted_ran.exists() and _is_a_whole_venv(tree / ".venv")


def test_git_ignores_what_a_venv_step_leaves_when_it_stops():
    names = set((SETUP.parent.parent / ".gitignore").read_text().splitlines())
    made = set(re.findall(r"\.venv\.\w+", _venv_step()))
    assert made and {f"{name}/" for name in made} <= names, made


def test_the_venv_step_stops_when_it_cannot_trust_the_folder(tmp_path):
    """A link in place of the copy, a copy another account can write, no
    copy: the step puts nothing there."""
    real = (tmp_path / "real").resolve()
    real.mkdir(mode=0o755)
    link = tmp_path / "copy-link"
    link.symlink_to(real)
    open_tree = (tmp_path / "open").resolve()
    open_tree.mkdir()
    open_tree.chmod(0o775)
    for tree in (link, open_tree, tmp_path / "missing"):
        r, _ = _run_venv_step(tmp_path, tree)
        assert r.returncode != 0, (tree, r.stdout, r.stderr)
    assert not list(real.iterdir()) and not list(open_tree.iterdir())


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
