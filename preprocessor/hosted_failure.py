"""A hosted model's run that gave no answer: why, what to do about it, and
whether it had already started work.

Which model takes the work over is model_routing.fallback's answer. Where
it gives one, the line says which model answers in place of the first
(`fell_back`). Where it gives none (one model is set up on this computer)
the work ends, and the line names that model, the reason and what to do
(`ended`). The lines carry no raw provider text and no host path.

`kind` names what happened. A spent limit, a sign-in that ended, a missing
program and a sandbox that did not pass its check are the kinds that a
second run a moment later would meet again, so run-agent.sh makes none. A
workspace that is at its spending cap or out of credits is a spent limit
with words of its own (`workspace_spent`): no time ends it, and the owner of
the workspace can. A busy service (too many requests or tokens in one
minute) is another kind: it passes, so it gets the second run.

`python3 hosted_failure.py ended --model codex` reads the error on stdin
and prints that line, for a scheduled run (run-agent.sh, run-plugin.sh).
With `--kind` it prints `<kind>|<line>`.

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

LIMIT, BUSY, SIGN_IN, MISSING, SANDBOX, PERMISSION, TIMEOUT, OTHER = (
    "limit", "busy", "sign-in", "missing", "sandbox", "permission", "timeout", "error")

# The ChatGPT workspace that Codex works in pays for the work. Its owner sets
# a cap on that and buys the credits: the provider's words, what happened and
# what the owner can do.
# "You hit your spend cap set by the owner of your workspace."
_CAP = re.compile(r"(?:hit|reached|exceeded) (?:your|its|the) (?:[a-z0-9-]+ ){0,2}spend(?:ing)? cap\b", re.I)
# "Your workspace is out of credits. Add credits to continue."
_NO_CREDITS = re.compile(r"\bworkspace (?:is|ran|has run) out of credits\b", re.I)
_WORKSPACE = ((_CAP, "has reached its spending cap", "can raise it"),
              (_NO_CREDITS, "is out of credits", "can add more"))
# In this order: the first kind with a hint in the error is the answer.
_HINTS = (
    # codex_confined.REFUSED; its reason follows, in words of any kind.
    (SANDBOX, re.compile(r"codex sandbox check has not passed")),
    (LIMIT, re.compile(r"usage[ _]limit|weekly limit|session limit|(?:hit|reached) your (?:[a-z0-9-]+ ){0,2}limit"
                       r"|(?<!disk )quota|out of credits|credit balance is too low|resource_exhausted|" + _CAP.pattern)),
    (BUSY, re.compile(r"rate[ _]limit|too many requests|\b429\b|overloaded")),
    (SIGN_IN, re.compile(r"\b401\b|unauthorized|not logged in|\bsign in\b|\blog in again\b|codex login|run /login"
                         r"|refresh token|token (?:has|is) expired|access token is invalid|invalid api key"
                         r"|authentication required|authentication failed|authentication_error"
                         r"|failed to authenticate|unauthenticated")),
    (MISSING, re.compile(r"codex not found|command not found|exit 127\b")),
    (PERMISSION, re.compile(r"permission denied")),
    (TIMEOUT, re.compile(r"timed out|print_timeout")),
)
# "... or try again at 5:05 PM.", "Please try again in 3 days 2 hours.",
# "try again in 2.5 hours". A match ends where a word or a number ends, so
# a form that it does not know gives no time.
_AGAIN = re.compile(r"try again (at|in) ([A-Za-z0-9](?:[A-Za-z0-9:, ]|(?<=\d)\.(?=\d)){1,40})(?!\w|[^\s\w]\w)", re.I)
TAIL = 600      # the error is the last thing a run writes


def kind(error: str) -> str:
    """What happened: LIMIT, BUSY, SIGN_IN, MISSING, SANDBOX, PERMISSION,
    TIMEOUT or OTHER."""
    text = str(error or "").lower()
    return next((k for k, hint in _HINTS if hint.search(text)), OTHER)


def _until(error: str, provider: str) -> str:
    """When a spent limit ends, in one sentence, where the error says it."""
    resets = cli_limit.resets_text(cli_limit.classify(stderr=str(error or ""))).rstrip(".")
    if resets:
        return f" It resets {resets}."
    again = _AGAIN.search(str(error or ""))
    return f" {provider} says to try again {again.group(1).lower()} {again.group(2).strip(' ,')}." if again else ""


def workspace_spent(error: str) -> tuple[str, str]:
    """For the LIMIT that stays until the owner of the workspace acts: what
    happened to the workspace and what the owner can do. ('', '') for any
    other error."""
    return next(((what, can) for hint, what, can in _WORKSPACE if hint.search(str(error or ""))), ("", ""))


def _web_chat() -> bool:
    """The chat is the web chat, which has the Settings pages."""
    try:
        import chat_notify
        return chat_notify.frontend_name() == "web"
    except Exception:       # the choice of chat cannot be read: name no page
        return False


def _besides(provider: str) -> str:
    """What the person can do with Claude in place of `provider`: pick it
    where it is set up here, else add it. '' for Claude itself, and on a
    chat with no Settings page to pick it on."""
    import model_routing as mr
    name = mr.MODEL_NAMES[mr.BASE]
    if provider == name:
        return ""
    try:
        here = mr.is_set_up(mr.BASE)
    except mr.SetUpUnread:
        return ""
    if not here:
        return f" You can also add {name} on the computer that runs the bot."
    return f" You can also pick {name} in Settings, under Models." if _web_chat() else ""


def _not_checked(error: str) -> bool:
    """True for a container that was not started since Codex was picked:
    codex_confined.container_refusal then gives no reason."""
    import codex_confined
    return codex_confined.REFUSED in str(error or "") and f"{codex_confined.REFUSED}: " not in str(error)


def detail(error: str, provider: str) -> str:
    """Why the run gave no answer, in plain words, with the time a spent
    limit ends where the error says it. Never the error's own text."""
    k = kind(error)
    what, can = workspace_spent(error)
    if what:
        return f"The {provider} workspace {what}. The owner of that workspace {can}."
    return {
        LIMIT: f"{provider} hit a usage limit." + (_until(error, provider) if k == LIMIT else ""),
        BUSY: f"{provider} was too busy.",
        SIGN_IN: f"The bot’s {provider} account needs to sign in.",
        MISSING: f"The bot has no {provider} program that it can run.",
        SANDBOX: f"{provider} is off, because its safety check " + (
            "has not run since you picked it." if _not_checked(error) else "did not pass."),
        PERMISSION: f"{provider} could not access a file it needed on the bot’s host.",
        TIMEOUT: f"{provider} timed out.",
    }.get(k, f"{provider} could not complete the request. The bot log has the details.")


# The AI services a person signs in to again from the chat, by name, and
# the words that ask for the card (hosted_signin.PROVIDERS). Where the card
# cannot work, the same words give the step on the computer.
CHAT_SIGN_IN = {"Codex": "connect Codex", "Claude": "connect Claude"}


def _chat_words(provider: str) -> str:
    """The words that bring this service's card, '' where it has none. On a
    Mac Claude signs in at the computer (hosted_signin._claude_here)."""
    return "" if provider == "Claude" and sys.platform == "darwin" else CHAT_SIGN_IN.get(provider, "")


def todo(error: str, provider: str, again: str = "ask again") -> str:
    """What the person can do about it, in one plain sentence. `again` is
    how this work is started once more."""
    k = kind(error)
    if any(workspace_spent(error)):
        return f"After that, {again}.{_besides(provider)}"
    if k == SANDBOX and _not_checked(error):
        import codex_confined
        return f"On the computer that runs the bot, type `{codex_confined.start_again()}`. Then {again}."
    if k == SIGN_IN and _chat_words(provider):
        return f"Say `{_chat_words(provider)}` in the chat to sign in again, then {again}."
    return {
        LIMIT: f"Wait until the limit resets, then {again}.",
        BUSY: f"Wait a few minutes, then {again}.",
        SIGN_IN: f"Sign in to {provider} again on the computer that runs it, then {again}.",
        MISSING: f"Set up {provider} on the computer that runs the bot, then {again}.",
        SANDBOX: f"Run setup again on the computer that runs the bot. It says what to change. Then {again}.",
    }.get(k, f"{again[:1].upper()}{again[1:]}. If it fails again, the computer that runs it needs a look.")


def with_card(line: str) -> str:
    """`line`, a failed reply's, once the sign-in card is under it: it
    points to the card in place of the words that ask for one."""
    for words in CHAT_SIGN_IN.values():
        line = line.replace(f"Say `{words}` in the chat to sign in again, then ask again.",
                            "Sign in again with the card below, then tap Try again.")
    return line


def fell_back(error: str, provider: str, other: str = "Claude") -> str:
    """The line for a run whose work `other` takes over."""
    line = f":warning: {detail(error, provider)} The bot tried {other} as a fallback."
    if kind(error) == SIGN_IN and provider in CHAT_SIGN_IN:
        words = _chat_words(provider)
        line += (f" Say `{words}` in the chat to sign in again." if words
                 else f" Sign in to {provider} again on the computer that runs it.")
    return line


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
    a run that is cut off and returns none.

    Codex can make its calls from a short script. The script shows as a
    `tool_call` item of its own (SCRIPT), and each command, file change and
    tool call in it as an item beside it, so the script alone is no change.
    An item can come a moment after its call began, and a script can go on
    in the background after its own item is done. So a run that used a script
    counts as started when it ends with a script or a command still open, or
    with no word from Codex that the turn ended (a time-out, a Stop, a
    crash). So does a run in which Codex says that it dropped events."""

    QUIET = frozenset({"agent_message", "reasoning", "web_search", "todo_list", "error", None, ""})
    SCRIPT = frozenset({"exec", "wait"})    # the call that runs a script, and the one that waits for it
    DROPPED = re.compile(r"\bdropped \d+ events?\b")

    def __init__(self, then=None):
        self.then, self.calls = then, []
        self._changed, self._scripts, self._ended, self._open = False, False, False, set()

    @property
    def started_work(self) -> bool:
        return self._changed or (self._scripts and (bool(self._open) or not self._ended))

    def __call__(self, ev) -> None:
        item, event = (ev.get("item"), ev.get("type")) if isinstance(ev, dict) else (None, None)
        if event in ("turn.started", "turn.completed", "turn.failed"):
            self._ended = event != "turn.started"
        if isinstance(item, dict):
            what, done = item.get("type"), event == "item.completed"
            command = str(item.get("command") or "")
            script = what == "tool_call" and item.get("tool") in self.SCRIPT
            self._scripts = self._scripts or script
            if script or what == "command_execution":
                (self._open.discard if done else self._open.add)(item.get("id"))
            if what == "command_execution":
                if changes_something(command):
                    self._changed = True
                if done:
                    self.calls.append(("Bash", 0.0, command[:600], str(item.get("aggregated_output") or "")[-300:],
                                       {"command": command}))
            elif not script and (what not in self.QUIET or self.DROPPED.search(str(item.get("message") or ""))):
                self._changed = True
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
    e.add_argument("--kind", action="store_true", help="print `<kind>|<line>`")
    a = ap.parse_args(argv)
    text = sys.stdin.read()[-TAIL:]
    print((f"{kind(text)}|" if a.kind else "") + ended(text, model_routing.MODEL_NAMES[a.model], again=a.again))
    return 0


if __name__ == "__main__":
    sys.exit(main())
