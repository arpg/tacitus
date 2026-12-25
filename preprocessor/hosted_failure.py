"""A hosted model's run that gave no answer: why, what to do about it, and
whether it had already started work.

Which model takes the work over is model_routing.fallback's answer. Where
it gives one, the line says which model answers in place of the first
(`fell_back`). Where it gives none (one model is set up on this computer)
the work ends, and the line names that model, the reason and what to do
(`ended`). The lines carry no raw provider text and no host path.

`python3 hosted_failure.py ended --model codex` reads the error on stdin
and prints that line, for a scheduled run (run-agent.sh, run-plugin.sh).

A run that already changed something is never handed to a second model,
which would do the same work twice. `Watch` reads a Codex run's events as
they arrive, so a run that is cut off still says what it had begun, and
`changes_something` reads one shell command. Every command that is not a
known read counts as a change.
"""
from __future__ import annotations

import re
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli_limit  # noqa: E402

LIMIT_HINTS = ("usage limit", "rate limit", "weekly limit", "session limit", "quota", "out of credits",
               "resource_exhausted", "hit your limit")
SIGN_IN_HINTS = ("401", "unauthorized", "not logged in", "sign in", "authentication required",
                 "authentication failed", "failed to authenticate", "unauthenticated",
                 "oauth access token is invalid")


def kind(error: str) -> str:
    """`limit`, `sign-in`, `permission`, `time` or '' for a run's error."""
    reason = str(error or "").lower()
    if any(hint in reason for hint in LIMIT_HINTS):
        return "limit"
    if any(hint in reason for hint in SIGN_IN_HINTS):
        return "sign-in"
    if "permission denied" in reason:
        return "permission"
    if "timed out" in reason or "print_timeout" in reason:
        return "time"
    return ""


def detail(error: str, provider: str) -> str:
    """Why the run gave no answer, in one plain sentence, and when a limit
    resets where the run says it."""
    resets = cli_limit.resets_text(cli_limit.classify(stderr=str(error or ""))).rstrip(".")
    return {
        "limit": f"{provider} hit a usage limit." + (f" It resets {resets}." if resets else ""),
        "sign-in": f"The bot’s {provider} account needs to sign in.",
        "permission": f"{provider} could not access a file it needed on the bot’s host.",
        "time": f"{provider} timed out.",
    }.get(kind(error), f"{provider} could not complete the request. The bot log has the details.")


def todo(error: str, provider: str, again: str = "ask again") -> str:
    """What the person can do about it, in one plain sentence. `again` is
    how this work is started once more."""
    return {
        "limit": f"Wait until the limit resets, then {again}.",
        "sign-in": f"Sign in to {provider} again on the computer that runs it, then {again}.",
    }.get(kind(error), f"{again[:1].upper()}{again[1:]}. If it fails again, the computer that runs it needs a look.")


def fell_back(error: str, provider: str, other: str = "Claude") -> str:
    """The line for a run whose work `other` takes over."""
    return f":warning: {detail(error, provider)} The bot tried {other} as a fallback."


def ended(error: str, provider: str, *, started_work: bool = False, again: str = "ask again") -> str:
    """The line for a run whose work no other model takes over: one model
    is set up here, or the run had already started work."""
    line = f":warning: {detail(error, provider)} "
    if started_work:
        return line + "It had already started the work. Check any cards below before retrying."
    return line + todo(error, provider, again)


# ── whether a run had started work ────────────────────────────────────

# Programs that only read, in any form this module lets through (no
# redirect into a file, no substitution).
READ_PROGRAMS = frozenset({
    "cat", "head", "tail", "jq", "ls", "grep", "egrep", "fgrep", "rg", "wc", "cut", "tr", "date",
    "pwd", "echo", "printf", "stat", "file", "which", "test", "[", "true", "false", "cd", "diff", "nl",
    "basename", "dirname", "realpath", "readlink", "sleep", "column", "whoami", "id"})
# Programs that read unless an argument makes them write or run something.
READ_UNLESS = {
    "sed": re.compile(r"^(-[a-zA-Z]*i|--in-place|-f|--file)|(^|[;}\s\d$/gpIM])[wWe](\s|$)"),
    "sort": re.compile(r"^(-[a-zA-Z]*o|--output|--compress-program)"),
    "find": re.compile(r"^-(exec|execdir|ok|okdir|delete|fprint|fprintf|fls)"),
}
# The EA's own scripts, beside the mail and calendar tools whose verbs
# codex_harness.is_ghost_read knows: the verbs that only read.
READ_VERBS = {
    "ledger": {"get", "list", "search", "types", "stats", "dump", "reply-queue", "proposals", "claims"},
    "project_store": {"pack", "match", "list", "get", "tree", "people", "suggest", "index", "files"},
    "booking_link": {"read", "propose"},
    "drive_client": {"read", "search", "accounts"},
    "preferences": {"render", "list", "show", "settings"},
    "style_profiles": {"get", "stats"},
    "session_index": {"*"},
    "fetch_url": {"*"},
    "doc_text": {"*"},
}
MAIL_TOOLS = ("mail_actions", "graph_actions", "gmail_client", "google_calendar_client", "scheduling_engine")
_SHELLS = ("sh", "bash", "zsh", "dash")
_ENDS = {";", "|", "||", "&&", "&", "|&", "\n"}
_NO_FILE = re.compile(r"\d*>\s*/dev/null|\d*>&\d")


def _reads_only(words: list[str], depth: int) -> bool:
    """One simple command, as words, is a known read."""
    while words and re.fullmatch(r"[A-Za-z_]\w*=.*", words[0], re.S):
        words = words[1:]
    if not words:
        return True
    prog, args = words[0].rsplit("/", 1)[-1], words[1:]
    if prog in _SHELLS:
        body = [i for i, a in enumerate(args) if re.fullmatch(r"-[a-z]*c", a)]
        return bool(body) and depth < 3 and len(args) == body[0] + 2 and _all_reads(args[-1], depth + 1)
    if prog in READ_PROGRAMS:
        return True
    if prog == "uniq":   # its second file is the one it writes
        return sum(not a.startswith("-") for a in args) < 2
    if prog in READ_UNLESS:
        return not any(READ_UNLESS[prog].search(a) for a in args)
    if re.fullmatch(r"python3?(\.\d+)?", prog) and args and args[0].endswith(".py"):
        tool = args[0].rsplit("/", 1)[-1][:-3]
        verb = next((a for a in args[1:] if not a.startswith("-")), "")
        if tool in MAIL_TOOLS:
            import codex_harness
            return bool(verb) and codex_harness.is_ghost_read(tool, verb)
        return bool({"*", verb} & READ_VERBS.get(tool, set()))
    return False


def _all_reads(command: str, depth: int = 0) -> bool:
    text = _NO_FILE.sub(" ", str(command or ""))
    if "`" in text or "$(" in text or "<(" in text or "\n" in text.strip():
        return False
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";|&<>()")
    lexer.whitespace_split, lexer.commenters = True, ""
    try:
        words = list(lexer)
    except ValueError:
        return False
    simple: list[str] = []
    for w in [*words, ";"]:
        if w in _ENDS:
            if not _reads_only(simple, depth):
                return False
            simple = []
        elif w and set(w) <= set(";|&<>()"):
            return False
        else:
            simple.append(w)
    return True


def changes_something(command: str) -> bool:
    """`command`, one shell command line a model ran, can change something:
    True for everything that is not a known read."""
    return not _all_reads(command)


class Watch:
    """Reads a Codex run's JSONL events as they arrive and passes each on
    to `then` (the turn's progress line). `started_work` turns True at a
    command that can change something, a file change or any tool this class
    does not know; `calls` keeps the commands, in the bot's row shape, for
    a run that is cut off and returns none."""

    QUIET = frozenset({"agent_message", "reasoning", "web_search", "todo_list", "error", None, ""})

    def __init__(self, then=None):
        self.then, self.started_work, self.calls = then, False, []

    def __call__(self, ev) -> None:
        item = ev.get("item") if isinstance(ev, dict) else None
        if isinstance(item, dict):
            what, begun = item.get("type"), ev.get("type") == "item.started"
            command = str(item.get("command") or "")
            if what == "command_execution":
                if changes_something(command):
                    self.started_work = True
                if not begun and ev.get("type") == "item.completed":
                    self.calls.append(("Bash", 0.0, command[:600], str(item.get("aggregated_output") or "")[-300:],
                                       {"command": command}))
            elif what not in self.QUIET:
                self.started_work = True
        if self.then is not None:
            self.then(ev)


def main(argv=None) -> int:
    import argparse
    import model_routing
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("ended", help="the line for a run no other model takes over; its error on stdin")
    e.add_argument("--model", required=True, choices=list(model_routing.MODEL_NAMES))
    e.add_argument("--again", default="ask again", help="how a person starts this work once more")
    a = ap.parse_args(argv)
    print(ended(sys.stdin.read(), model_routing.MODEL_NAMES[a.model], again=a.again))
    return 0


if __name__ == "__main__":
    sys.exit(main())
