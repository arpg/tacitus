#!/usr/bin/env python3
"""Claude Code's sign-ins on this computer: whose they are, whether each
is there, when it ends, and Claude Code's own sign-in run for the chat
(hosted_signin.py; docs/security-model.md, "AI sign-in from the chat").

Two accounts can run Claude Code, each with a sign-in of its own:

  assistant  ea-bot, whose Claude answers chat turns and scheduled runs;
  owner      this user, whose Claude sorts the mail (mail_tagger.py), and
             only while the routing table gives that task to Claude. In the
             Docker install a person may leave this one out (docs/docker.md,
             Mail sorting).

Claude Code signs itself in, as it does in a terminal. This module starts
`claude auth login` as the account that needs it, with that account's own
home, and passes text between the program and the person: the link that it
prints, and the code that the person got on Anthropic's page. Claude Code
exchanges the code and keeps its login where it always does. Nothing here
opens the file it keeps the login in, or holds the code after it is
written to the program.

`claude auth status` says whether there is a login and when it ends. It
reads what the program keeps and starts no model run. A token kept in the
account's settings (scripts/install/ea-bot-token.sh) goes before a login
made in a browser, and `status` reports it as a login whatever Anthropic
says of it. So `settle` proves a new login with one short run that leaves
the kept token out, and takes the token away only when that run answered
and the token is one that Anthropic refuses.

`status` does not ask Anthropic, so each run hands its result over: the mail
tagger to `note_owner`, the bot's runner and the scheduled runs' pipe
(log_claude_cost.py) to `note_run`. `claude-runs.json` (the owner's own log
folder, the form of codex_login's record) keeps when a run of each account
was last turned away for the sign-in, and when the login of that run ends,
and no text. A run that answers removes it, and so do one that met a spent
limit, a new sign-in from the chat that is taken, and a new token that
answered (ea-bot-token.sh). The assistant's ends too with a sign-in at the
computer (`refused`).

    claude_login.py status        print the states
    claude_login.py answered      the assistant's sign-in answered a run
    claude_login.py sorts-mail    exit 0 when Claude sorts the mail
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import codex_login  # noqa: E402
from codex_login import ASSISTANT, OWNER, SIGNED_IN, SIGNED_OUT, bounded, in_docker  # noqa: E402

RECORD = "claude-runs.json"

# How long one proving run may take.
TURN_S = 60
# The settings variable of a kept token, and the one that keeps an account's
# claude.ai connectors out of its runs.
TOKEN_VAR = "CLAUDE_CODE_OAUTH_TOKEN"
CONNECTORS_VAR = "ENABLE_CLAUDEAI_MCP_SERVERS"
# Makes the token that lasts about a year, the login of a Mac's assistant.
TOKEN_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "install" / "ea-bot-token.sh"
_KEEP_ENV = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR",
             "NODE_EXTRA_CA_CERTS")
# Claude Code's words for a login or a token that Anthropic turns away. Other
# errors speak of a certificate that expired or of /login too.
_TURNED_AWAY = re.compile(r"\boauth (?:access )?token (?:has |has been |is )?(?:expired|revoked|invalid)\b"
                          r"|\binvalid (?:bearer|auth) token\b|\blogin (?:expired|reached its time limit)\b"
                          r"|\bnot logged in\b|\bapi error: 401\b", re.I)

# Runs `claude auth login` as the account: its output comes out, the lines
# that come in go to it. The end of the input, a signal or the time limit
# ends the program and all it started, so a bot that stops leaves none.
# The program opens no browser here: the person's own device does. So its
# BROWSER names nothing that can run, and it starts no other program with
# the link.
_RUNNER = r'''
import os, selectors, signal, subprocess, sys, time
exe, limit = sys.argv[1], time.monotonic() + float(sys.argv[2])
os.umask(0o077)
os.chdir(os.environ["HOME"])
def stop(*_):
    raise SystemExit(143)
for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
    signal.signal(s, stop)
child = subprocess.Popen([exe, "auth", "login"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, start_new_session=True,
                         env=dict(os.environ, BROWSER="/nonexistent", NO_COLOR="1", TERM="dumb"))
try:
    with selectors.DefaultSelector() as sel:
        sel.register(child.stdout, selectors.EVENT_READ)
        sel.register(0, selectors.EVENT_READ)
        while True:
            if time.monotonic() > limit:
                raise SystemExit(124)
            ready = sel.select(1)
            if not ready and child.poll() is not None:
                raise SystemExit(child.returncode)      # what it left behind holds the pipe
            for key, _ in ready:
                got = os.read(key.fd, 4096)
                if key.fd:
                    if not got:
                        try:
                            raise SystemExit(child.wait(10))
                        except subprocess.TimeoutExpired:
                            raise SystemExit(124)   # not its own word: 1 would be
                    os.write(1, got)
                elif not got:
                    raise SystemExit(130)
                else:
                    child.stdin.write(got)
                    child.stdin.flush()
                    del got
finally:
    for sig, wait in ((signal.SIGTERM, 3), (signal.SIGKILL, 5)):
        try:
            os.killpg(child.pid, sig)
        except OSError:
            pass
        try:
            child.wait(wait)
        except subprocess.TimeoutExpired:
            pass
'''

# The account's own settings file: whether it keeps a token ("yes" or
# "no"), or the token taken out of it. Prints one word, never a value.
_SETTINGS = r'''
import json, os, secrets, stat, sys
mode, var, off = sys.argv[1], sys.argv[2], sys.argv[3]
home = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.environ["HOME"], ".claude")
path = os.path.join(home, "settings.json")
os.umask(0o077)
def say(word):
    print(word)
    raise SystemExit(0)
try:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        say("unread")
    with os.fdopen(fd) as fh:
        doc = json.load(fh)
    env = doc.get("env") or {}
    kept = bool(env.get(var))
except FileNotFoundError:
    say("no")
except (OSError, ValueError, AttributeError):
    say("unread")
if mode == "look" or not kept:
    say("yes" if kept else "no")
del env[var]
if off:
    env.setdefault(off, "false")
tmp = "%s.%s.tmp" % (path, secrets.token_hex(8))
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
try:
    with os.fdopen(fd, "w") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
        fh.flush()
        os.fsync(fd)
    os.replace(tmp, path)
except BaseException:
    os.unlink(tmp)
    raise
say("gone")
'''


# ── the programs ─────────────────────────────────────────────────────

def owner_binary() -> str:
    """This user's own Claude Code, '' without one: the one that the mail
    tagger runs (mail_tagger._claude_cmd)."""
    named = os.environ.get("EA_CLAUDE_BIN")
    exe = shutil.which(named or "claude")
    near = Path.home() / ".local" / "bin" / "claude"
    return os.path.abspath(exe) if exe else str(near) if not named and near.exists() else ""


def _as(account: str) -> tuple[list[str], dict | None]:
    """The start of a command line that runs as `account`, and its
    environment: the account's home, a path, how to reach the network."""
    if account == ASSISTANT:
        import codex_harness
        return codex_harness._bot_env(), None
    keep = {k: v for k, v in os.environ.items() if k.upper() in _KEEP_ENV or k == "CLAUDE_CONFIG_DIR"}
    exe = owner_binary()
    here = [str(Path(exe).parent)] if exe else []
    return [], {**keep, "HOME": str(Path.home()), "LANG": "C.UTF-8",
                "PATH": os.pathsep.join([*here, "/usr/local/bin", "/usr/bin", "/bin"])}


def program(account: str) -> str:
    """The Claude Code that `account` runs, '' without one. The
    assistant's is looked at as the assistant, in the order of its turns."""
    if account == OWNER:
        return owner_binary()
    import codex_harness
    start, env = _as(account)
    for exe in (f"{codex_harness.BOT_HOME}/.local/bin/claude", "/usr/local/bin/claude", "/usr/bin/claude"):
        r = bounded(start + ["test", "-x", exe], env=env, timeout=10)
        if r is None:
            return ""
        if r.returncode == 0:
            return exe
    return ""


def status(account: str) -> dict:
    """`claude auth status` of the account; {} when it did not answer. It
    holds the account's address: nothing of it is shown, logged or kept."""
    exe = program(account)
    start, env = _as(account)
    r = bounded([*start, exe, "auth", "status"], env=env, text=True) if exe else None
    try:
        doc = json.loads(r.stdout) if r is not None else {}
    except ValueError:
        return {}
    return doc if isinstance(doc, dict) and isinstance(doc.get("loggedIn"), bool) else {}


def _ends(said: dict) -> float | None:
    """When the login that `status` told of ends, where it says so."""
    try:
        return datetime.fromisoformat(str(said.get("loginExpiresAt")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _login_used(said: dict) -> str:
    """A login by the time it ends, "no end" where the program names none,
    and '' where the program did not answer."""
    ends = _ends(said)
    return "" if not said else "no end" if ends is None else str(int(ends))


def state(account: str) -> tuple[bool | None, float | None]:
    """Whether the account is signed in (None: it could not be asked), and
    when its login ends, where the program says it. The assistant counts as
    signed out while its last run was turned away: `auth status` cannot tell."""
    said = status(account)
    ok = said.get("loggedIn")
    if account == ASSISTANT and refused(ASSISTANT, said):
        ok = False
    ends = _ends(said)
    if ends is not None and ends < time.time():
        ok = False
    return ok, ends


def note(account: str, error: str) -> None:
    """Keep what one run of `account`'s Claude says of its sign-in: `error`
    as the run gave it, '' when it answered. Anthropic tells a spent limit
    only to an account that is signed in."""
    import hosted_failure as hf
    codex_login.keep(account, lambda: {"": "", hf.LIMIT: "", hf.SIGN_IN: "refused"}.get(error and hf.kind(error)),
                     RECORD, login=(lambda: _login_used(status(ASSISTANT))) if account == ASSISTANT else None)


def note_owner(error: str) -> None:
    """`note` for the owner's own Claude, which sorts the mail."""
    note(OWNER, error)


def note_run(result, lost: str = "") -> None:
    """`note` for one run of the assistant's Claude: its stream's `result`
    event, and the words of a lost sign-in where the caller met them outside
    it. A text that a model wrote is an answer, whatever words it holds.
    Never raises."""
    doc = result if isinstance(result, dict) else {}
    usage = doc.get("usage")
    wrote = isinstance(usage, dict) and usage.get("output_tokens")
    note(ASSISTANT, "" if wrote and not doc.get("is_error") else lost or str(doc.get("result") or "no answer"))


def _owner_folder() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def refused(account: str, said: dict | None = None) -> bool:
    """The last run of `account`'s Claude was turned away for its sign-in.
    For the assistant, a new sign-in at the computer ends this too: the
    login that is there (`said`: what `status` says of it) ends at another
    time than the one of that run. A kept token has no end, so the script
    that makes one says `answered`. The owner's ends with the next answer
    alone."""
    if codex_login.recorded_at(account, "refused", RECORD) is None:
        return False
    used = (codex_login._records(RECORD).get(account) or {}).get("login") if account == ASSISTANT else ""
    if not used:
        return True
    said = status(account) if said is None else said
    return not said.get("loggedIn") or _ends(said) is None or _login_used(said) == used


def owner_refused() -> bool:
    """`refused` for the owner's own Claude: the last run that sorts the mail."""
    return refused(OWNER)


def sorts_mail() -> bool:
    """The mail tagger is on, no local model tags, and the routing table
    gives the task to Claude."""
    return codex_login.sorts_mail("claude")


def owner_used() -> bool:
    """The owner's own Claude has work: it sorts the mail (sorts_mail). In
    the Docker install it counts only in a container with the owner-claude
    volume: no other one sees that sign-in, nor can make it."""
    import codex_confined
    return sorts_mail() and (not codex_confined.in_image() or os.path.ismount(_owner_folder()))


def owner_left_out() -> bool:
    """This is the Docker install, and the person made no Claude sign-in of
    their own. False too in a container without the owner-claude volume (the
    bot's): it cannot tell a sign-in that is not made from one it does not
    see."""
    import codex_confined
    return codex_confined.in_image() and os.path.ismount(_owner_folder()) \
        and status(OWNER).get("loggedIn") is False


def owner_turned_away() -> bool:
    """In a container without the owner-claude volume (the bot's): Claude is
    to sort the mail, and its last run was turned away for the owner's
    sign-in. `state` cannot tell there, since the sign-in is not to be seen."""
    import codex_confined
    return bool(codex_confined.in_image() and not os.path.ismount(_owner_folder()) and sorts_mail()
                and owner_refused())


def sign_in_command(account: str, exe: str = "") -> str:
    """The one step at the computer that signs `account` in again: a command
    to paste as it stands. Claude Code offers its other ways to sign in
    there. On a Mac the assistant has no keychain, so its login is the token
    that lasts about a year (docs/macos-claude-binary.md). `exe`: the
    assistant's Claude Code, where the caller knows it."""
    import codex_harness
    if in_docker():
        return f"docker compose run --rm {'owner' if account == OWNER else 'agent'} claude auth login"
    if account == OWNER:
        return "claude auth login"
    if sys.platform == "darwin":
        return shlex.join(["bash", str(TOKEN_SCRIPT)])
    home = codex_harness.BOT_HOME
    return "cd / && " + shlex.join(["sudo", "-u", codex_harness.RESIDENT, "env", f"HOME={home}",
                                    exe or f"{home}/.local/bin/claude", "auth", "login"])


# Turns mail sorting on or off (user_init.phase_sorting).
SORTING_STEP = "python3 scripts/install/user_init.py --phase sorting"


def no_sign_in_sorts() -> bool:
    """A Mac, where a new sign-in of the owner's does not bring mail sorting
    back: Claude Code keeps it in the keychain, which a job on the schedule
    cannot open (docs/macos-claude-binary.md)."""
    return sys.platform == "darwin" and not in_docker()


def token_place(account: str) -> str:
    """Where a token of `account` is kept, for a step that a person does
    there: the settings file, which the Docker install has in a volume."""
    import codex_harness
    home = f"{codex_harness.BOT_HOME}/.claude" if account == ASSISTANT else \
        os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude")
    return f"`{home}/settings.json`" + (" in the container (docs/docker.md, Claude login)" if in_docker() else "")


def runner(account: str, exe: str, limit_s: float) -> tuple[list[str], dict | None]:
    """The command line that runs `exe auth login` as `account`, with its
    environment. The code never stands on it."""
    start, env = _as(account)
    return [*start, "/usr/bin/python3", "-I", "-c", _RUNNER, exe, str(int(limit_s))], env


# ── after a sign-in ──────────────────────────────────────────────────

def turn_command(exe: str, *, kept_token: bool) -> list[str]:
    """One short run of Claude Code with no tool and no connector. Without
    `kept_token` it leaves out the token in the account's settings, so the
    login made in the browser answers."""
    import claude_cli
    cmd = [exe, "-p", "Reply with the word OK", "--model", "haiku", "--output-format", "json",
           "--strict-mcp-config", "--tools", "", *claude_cli.permission_flags()]
    return cmd if kept_token else cmd + ["--settings", json.dumps({"env": {TOKEN_VAR: ""}})]


def _turn(account: str, exe: str, *, kept_token: bool) -> str:
    """What one short run says of the login: "ok", "refused", or '' when it
    says nothing either way (a spent limit, no network, a certificate, an
    account that may not do this, no answer)."""
    start, env = _as(account)
    r = bounded(start + turn_command(exe, kept_token=kept_token), env=env, text=True, timeout=TURN_S)
    try:
        doc = json.loads(r.stdout) if r is not None else {}
    except ValueError:
        doc = {}
    if not isinstance(doc, dict) or "is_error" not in doc:
        return ""
    if not doc["is_error"]:
        # Without a login Claude Code answers with this line and no error.
        return "refused" if "not logged in" in str(doc.get("result")).lower() else "ok"
    # A 403 alone is about the account, the network or the place, not the login.
    turned = doc.get("api_error_status") == 401 or _TURNED_AWAY.search(str(doc.get("result") or ""))
    return "refused" if turned else ""


def _settings(account: str, mode: str) -> str:
    start, env = _as(account)
    # Only the assistant's connectors: an account whose kept token loaded
    # none does not start to load them with a login that can.
    off = CONNECTORS_VAR if account == ASSISTANT else ""
    r = bounded([*start, "/usr/bin/python3", "-I", "-c", _SETTINGS, mode, TOKEN_VAR, off], env=env, text=True)
    return r.stdout.strip() if r is not None and r.returncode == 0 else ""


def settle(account: str) -> tuple[str, str]:
    """After `claude auth login` said that it is done: what one run on the
    new login says ("ok", "refused" or ''), and what became of a token kept
    in the settings: "none" (nothing stands in front of the new login),
    "works" (left alone), "gone" (Anthropic refuses it, so it is taken out),
    "stuck" (Anthropic refuses it, and it could not be taken out) or "kept"
    (left, since nothing proved that it is of no use). The token goes only
    after the new login answered. Settings that cannot be read may hold one,
    so there the run that uses them says it."""
    exe = program(account)
    proof = _turn(account, exe, kept_token=False) if exe else ""
    kept = _settings(account, "look")
    if kept == "no":
        return proof, "none"
    if proof != "ok":
        return proof, "kept"
    old = _turn(account, exe, kept_token=True)
    if old == "ok":
        return proof, "works" if kept == "yes" else "none"
    if old == "refused":
        return proof, "gone" if kept == "yes" and _settings(account, "drop") == "gone" else "stuck"
    return proof, "kept"


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv == ["sorts-mail"]:
        return 0 if sorts_mail() else 1
    if argv == ["answered"]:
        note(ASSISTANT, "")
        return 0
    if argv != ["status"]:
        print(__doc__)
        return 2
    print(json.dumps({a: {True: SIGNED_IN, False: SIGNED_OUT}.get(state(a)[0], "unknown")
                      for a in (ASSISTANT, OWNER)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
