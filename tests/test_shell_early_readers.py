"""A shell script under pipefail never reads a variable's text through a pipe
into a command that stops early (`echo "$x" | head -1 | grep -q ...`).

bash writes a variable line by line. A reader that has its answer leaves, the
writer gets SIGPIPE, and under pipefail the pipeline fails: a match is then
read as no match, by chance. A here-string has no writer to end.

The check of every script reads one command at a time and looks for `echo` or
`printf` piped into `grep` with -q or -m, and, where the script also runs
under errexit, into a `head` whose output is assigned. It does not see another
writer or reader (`cat f |`, `| sed 1q`), a `{ ...; }` group as the writer, or
a `head` inside a test (`[[ $(echo "$x" | head -1) == a ]]`).
"""

import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
RUN_AGENT = (REPO / "run-agent.sh").read_text()
# More than a pipe holds, so a writer cannot finish before its reader leaves.
LONG = "One more line of the report.\n" * 20_000
WIDE = "x" * 300_000


def _function(name: str) -> str:
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", RUN_AGENT, re.M | re.S).group(0)


def _run(call: str, output: str) -> str:
    r = subprocess.run(["bash", "-c", "set -euo pipefail\nlog() { :; }\nCLAUDE_OUTPUT=$(cat)\n"
                        + _function("says_model_error") + _function("validate_output") + call],
                       input=output, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@pytest.mark.parametrize("agent", ["morning-briefing", "afternoon-catchup", "list-digest"])
def test_a_long_report_with_a_good_first_line_is_valid(agent):
    assert _run(f'echo "$(validate_output "$CLAUDE_OUTPUT" {agent})"', ":sunny: *Morning*\n" + LONG) == "ok"


def test_a_long_report_without_the_first_line_is_still_refused():
    assert _run('echo "$(validate_output "$CLAUDE_OUTPUT" morning-briefing)"', "Good morning.\n" + LONG).startswith(
        "missing-format-anchor")


def test_a_status_text_with_long_lines_is_still_refused():
    out = f"State updated.\n{WIDE}\n{WIDE}\n"
    assert _run('echo "$(validate_output "$CLAUDE_OUTPUT" weekly-audit)"', out) == "meta-commentary: state updated"


def test_a_model_error_with_long_text_after_it_is_still_an_error():
    call = 'if says_model_error "$CLAUDE_OUTPUT"; then echo error; else echo report; fi'
    for rest in (LONG, f"{WIDE}\n{WIDE}\n"):
        assert _run(call, "You've hit your weekly limit\n" + rest) == "error"


def test_nothing_relevant_with_long_text_after_it_stays_silent():
    start = RUN_AGENT.index('LIST_DIGEST_DISPOSITION=""\n')
    block = RUN_AGENT[start:RUN_AGENT.index("\nfi\n", start) + 4]
    call = 'AGENT=list-digest VALIDATION=ok\n' + block + 'echo "$LIST_DIGEST_DISPOSITION"'
    assert _run(call, "NOTHING_RELEVANT\n" + LONG) == "silent"


# ── every script ─────────────────────────────────────────────────────
_QUOTED = r""""(?:\\.|[^"\\])*"|'[^']*'|\\."""
# Up to a pipe, then what may stand before the reader's name.
_STAGES = rf"(?:{_QUOTED}|(?!&&|\|\||;)[^\"'\\])*\|&?\s*(?:\w+=\S*\s+|command\s+)*(?:[\w./]*/)?"
# grep's own words: not past the end of the command, a comment or `--`.
_WORDS = rf"(?:(?!#|--\s)(?:{_QUOTED}|[^\s;&|()\"'\\])+\s+)*?"
_QUIET_GREP = re.compile(r"\b(?:echo|printf)\b" + _STAGES + r"[ef]?grep\s+" + _WORDS
                         + r"(?:-[a-zA-Z]*[qm]|--(?:quiet|silent|max-count)\b)")
# `x=$(printf ... | head -1)` ends a script that also runs under errexit.
_HEAD_VALUE = re.compile(r"\b\w+=\"?\$\((?:echo|printf)\b" + _STAGES + r"head\b")


def _commands(text: str) -> list[str]:
    """The script's commands, one a line: no comments, a pipeline whole."""
    text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    text = re.sub(r"\\\n\s*", " ", text)
    return re.sub(r"(\|&?)[ \t]*\n\s*", r"\1 ", text).splitlines()


def _offences(text: str) -> list[str]:
    errexit = re.search(r"^set -(?:\w*e|.*\berrexit\b)", text, re.M)
    return [c.strip() for c in _commands(text)
            if _QUIET_GREP.search(c) or (errexit and _HEAD_VALUE.search(c))]


def _pipefail_scripts() -> dict[str, str]:
    """The tracked shell scripts that set pipefail, and the ones with no
    interpreter line, which run in the shell of the script that reads them."""
    names = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True, text=True, check=True).stdout
    found = {}
    for name in filter(None, names.split("\0")):
        path = REPO / name
        if not path.is_file() or path.suffix not in ("", ".sh"):
            continue
        text = path.read_text(errors="replace")
        shell = re.match(r"#!.*\b(?:ba|z)?sh\b", text)
        if (shell and re.search(r"^set -.*\bpipefail\b", text, re.M)) or (path.suffix == ".sh" and text[:2] != "#!"):
            found[name] = text
    return found


def test_no_pipefail_script_pipes_a_variable_into_an_early_reader():
    scripts = _pipefail_scripts()
    assert {"run-agent.sh", "run-plugin.sh", "deploy/apply-host.sh", "deploy/harden-steps.sh"} <= set(scripts)
    bad = [f"{name}: {command}" for name, text in scripts.items() for command in _offences(text)]
    assert not bad, ("the writer can end with SIGPIPE and fail the pipeline; "
                     'use a here-string, grep -q PATTERN <<< "$x":\n' + "\n".join(bad))


@pytest.mark.parametrize("command", [
    'if ! echo "$x" | head -1 | grep -qE "^a"; then',
    "printf '%s' \"$x\" | grep -q A && echo yes",
    'printf "%s\\n" "$x" \\\n    | cut -f2 |\n  grep -F -q a',
    'if echo "$x" | LC_ALL=C grep -q A; then',
    'if echo "$x" | command grep --silent A; then',
    'if echo "$x" | /usr/bin/grep -m1 A >/dev/null; then',
    'if echo "a; $x" | grep -E "a b|c" -q; then',
    'set -e\nfirst=$(printf "%s" "$x" | head -1)',
    'set -o errexit\nfirst="$(echo "$x" | head -1)"',
])
def test_the_check_sees_the_shape(command):
    assert _offences(command)


@pytest.mark.parametrize("command", [
    'if grep -q A <<< "$x"; then echo "a | b"; fi',
    'echo start; id -nG | grep -qx ea',
    '# echo "$x" | grep -q A',
    'printf "%s\\n" "$x" | grep -c A',
    'echo "$x" | grep -c a; grep -q b f',
    'echo "$x" | grep -v a > f && grep -q b f',
    'echo "$x" | grep a  # not -q',
    'echo "$x" | grep -- -quit',
    '[ $(echo "$x" | grep -c a) -eq 1 ]',
    'echo "a"; id -nG | tee "f" | grep -qx ea',
])
def test_the_check_lets_the_rest_pass(command):
    assert not _offences(command)
