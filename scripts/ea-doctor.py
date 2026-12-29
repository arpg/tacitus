#!/usr/bin/env python3
"""ea-doctor: is this install complete? Read-only. Never changes anything.

The pieces a working install needs are spread across docs/SETUP.md's
appendices, two setup scripts and a crontab file. This script is the
checklist as code: every prerequisite the running system depends on,
checked the way the system checks it, with the fix printed next to each
miss.

    python3 scripts/ea-doctor.py            # the live install (~/.ea, services, Slack)
    python3 scripts/ea-doctor.py --ci       # templates only; no network, no system state
    python3 scripts/ea-doctor.py --json     # machine-readable
    python3 scripts/ea-doctor.py --profile reviewer \
        --expect-missing "ea-bot: Claude login,auth: msal_token_cache.json"
                                            # an install with no accounts yet: exit 0
                                            # when only the named checks FAIL

Exit 1 when any check FAILS (WARNs are advisory). `--ci` never fails on
system state, so it can run in the test wall on any machine.
`--expect-missing` names checks (or prefixes of their names) whose FAIL
is expected; docs/install-testing.md lists the names an install with no
accounts produces. `--probe-claude` and `--probe-codex` each spend one
model call and are opt-in.
"""
from __future__ import annotations

import argparse
import grp
import json
import os
import pwd
import re
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
# This release's pinned packages first (docs/updates.md, "New packages"): the
# package rows (slack: packages) then see what the services import.
import release_packages  # noqa: E402,F401
RESULTS: list[dict] = []
# Chat-dependent checks are required only when the mode has a chat.
NEEDS_CHAT = True
# The EA-Managed calendar is required when the mode can create real
# calendar events (the Create button); in the reviewer mode Google
# Calendar is optional (docs/SETUP.md "Google OAuth app"), so its checks WARN.
NEEDS_CALENDAR = True
# The install's drafting switch ("drafting": false turns it off in any mode).
DRAFTING = True
SLACK_CONFIG = ("slack_webhooks.json", "ea-channels.json")

REQUIRED_CONFIG = (
    "user-profile.json", "scheduling-preferences.json", "autonomy-tiers.json",
    "ea-config.json", "slack_webhooks.json", "vip_senders.txt",
    "preferences.json", "list-digests.json", "ea-channels.json",
)
OPTIONAL_CONFIG = ("reimbursement-config.json", "deadline-senders.json",
                   "group-senders.json", "preprocessor-config.json",
                   "style-audiences.json")
REQUIRED_ENV = ("EA_SLACK_CHANNEL_ID", "EA_SLACK_CHANNEL_NAME", "EA_SLACK_OWNER_ID")
OPTIONAL_ENV = ("EA_SCHED_CHANNEL_ID", "EA_MODEL", "EA_RESIDENT_MODEL", "EA_BRIEFING_MODEL",
                "EA_LITERAL_COMMANDS",
                "EA_DASH_TOKEN", "EA_DASH_BIND", "EA_DASH_PORT")
REQUIRED_SECRETS = ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN")
# The secrets each chat frontend needs (chat.frontend in ea-config.json).
# The bot's own web chat needs none.
FRONTEND_SECRETS = {"slack": ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN"), "web": (), "memory": ()}
# The chat frontends the bot runs: the web chat (self-hosted) and Slack;
# `memory` is the test adapter (check_chat warns on it).
CHAT_FRONTENDS = ("web", "slack", "memory")
CHAT_FRONTEND = "slack"
CHAT_CFG: dict = {}
# What the bot actually calls; the app must grant every one of these.
REQUIRED_SLACK_SCOPES = ("chat:write", "channels:history", "channels:read",
                         "groups:history", "groups:read", "groups:write",
                         "im:history", "im:write", "files:read", "files:write",
                         "reactions:write")
SERVICES = (("ea-chat-bot", True), ("ea-dashboard", False), ("ea-mail-mediator", False))
# Services that run as the owner's systemd user unit (deploy/enable-dashboard.sh);
# the check asks the user manager when the system has no such unit.
USER_UNIT_SERVICES = ("ea-dashboard",)
PLACEHOLDERS = {"Your Name", "your.email@example.com", "REPLACE_ME", "CHANGEME", ""}


def rec(status: str, name: str, detail: str = "", fix: str = "") -> None:
    RESULTS.append({"status": status, "name": name, "detail": detail, "fix": fix})


def _bot_log_shown() -> str:
    """The bot's log as the owner types it: slack-bot.log on an install
    that has it, else chat-bot.log (log_paths.bot_log_name)."""
    try:
        from log_paths import bot_log_name
        from owner_trust import private_dir
        return f"~/.ea-private/logs/{bot_log_name(private_dir() / 'logs')}"
    except Exception:
        return "~/.ea-private/logs/chat-bot.log"


def ok(name, detail="", _fix=""):
    rec("PASS", name, detail)


def warn(name, detail="", fix=""):
    rec("WARN", name, detail, fix)


def info(name, detail="", _fix=""):
    """An optional setting left at its default: shown, never a warning."""
    rec("INFO", name, detail)


def fail(name, detail="", fix=""):
    rec("FAIL", name, detail, fix)


# --share: the output a user pastes into a public issue. Addresses, the
# account names in home paths, host names and long ids become fixed
# placeholders, so the shape of the report survives and the identities do
# not. The masking runs on the rendered text, never on the checks. The
# rules live in log_redact, which the web chat's status light shares.
from log_redact import share_mask  # noqa: E402,F401


def header() -> str:
    """The line above the rows: the product's name, and Tacitus under a
    product of another name (scripts/install/product_name.py)."""
    try:
        sys.path.append(str(REPO / "scripts" / "install"))  # appended: shadows nothing
        import product_name
        name = product_name.product_name()
    except Exception:
        name = "Tacitus"
    return f"{name} health check" + ("" if name == "Tacitus" else ", powered by Tacitus")


def _read_env(path: Path) -> dict:
    out: dict = {}
    try:
        for ln in path.read_text().splitlines():
            m = re.match(r'\s*(?:export\s+)?([A-Z_][A-Z0-9_]*)\s*=\s*"?([^"\n]*)"?\s*$', ln)
            if m:
                out[m.group(1)] = m.group(2).strip()
    except OSError:
        pass
    return out


def _json_ok(path: Path) -> tuple[bool, str]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if path.name == "ea-config.json" and not isinstance(doc, dict):
            return False, "not a JSON object"
        return True, ""
    except UnicodeDecodeError:
        return False, "not UTF-8 text"
    except ValueError as e:
        return False, f"invalid JSON: {e}"
    except OSError as e:
        return False, str(e)


# ── checks ────────────────────────────────────────────────────────────

def check_repo():
    for rel, why in (("scripts/disallowed-tools.txt", "the send/create deny list every lane loads"),
                     ("skills/morning-briefing.md", "the briefing skill"),
                     ("config/user-profile.json", "the profile template")):
        p = REPO / rel
        if p.exists():
            ok(f"repo: {rel}")
        else:
            fail(
                f"repo: {rel}", f"missing ({why})",
                "copy it from the repo at github.com/arpg/tacitus or restore from git")
    v = sys.version_info
    if v >= (3, 10):
        ok("python", f"{v.major}.{v.minor}")
    else:
        fail("python", f"{v.major}.{v.minor}", "Python 3.10+ is required (3.12+ on Ubuntu 24.04, see docs/SETUP.md 'Python packages in three places')")


def check_templates():
    cfg = REPO / "config"
    for name in REQUIRED_CONFIG:
        p = cfg / name
        if not p.exists():
            fail(f"template: config/{name}", "missing from the repo", "restore it; scripts/install/setup.sh copies the templates from here (docs/SETUP.md 'Config files')")
            continue
        if name.endswith(".json"):
            good, why = _json_ok(p)
            (ok if good else fail)(f"template: config/{name}", why, "fix the template JSON")
        else:
            ok(f"template: config/{name}")


def _resident_home() -> Path:
    """ea-bot's home, from the one place the code takes it
    (owner_trust.resident_home: EA_BOT_HOME, else the account's passwd
    home). KeyError when the account does not exist."""
    pwd.getpwnam("ea-bot")
    import owner_trust
    return owner_trust.resident_home("ea-bot")


def _as_ea_bot(*cmd: str) -> subprocess.CompletedProcess | None:
    """Run a read-only probe as ea-bot (sudo -n; the owner may run commands
    as ea-bot). ea-bot's ~/.claude is 0700, so the owner cannot look inside
    it directly. None when sudo would ask for a password."""
    try:
        r = subprocess.run(["sudo", "-n", "-u", "ea-bot", *cmd], capture_output=True,
                           text=True, timeout=20, cwd="/")
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0 and "password is required" in r.stderr:
        return None
    return r


def _login_state(stdout: str) -> bool | None:
    """`claude auth status` output: logged in or not, by the CLI's own
    word; None when the text is not its JSON with a boolean loggedIn."""
    try:
        d = json.loads(stdout.strip() or "{}")
    except ValueError:
        return None
    v = d.get("loggedIn") if isinstance(d, dict) else None
    return v if isinstance(v, bool) else None


ENABLE_CODEX = f"bash {shlex.quote(str(REPO / 'deploy/enable-codex.sh'))}"
ADD_CLAUDE = f"bash {shlex.quote(str(REPO / 'scripts/install/ea-bot-token.sh'))}"
# In a container setup asks which AI does the work, each time it runs.
CONTAINER_SETUP = "docker compose run --rm setup"

NO_MODEL = "ea-bot: a model to answer with"


def _add_model(model: str) -> str:
    """The command that puts `model` on ea-bot's account."""
    if _in_container():
        return CONTAINER_SETUP
    return ENABLE_CODEX if model == "codex" else ADD_CLAUDE


def _model_picked() -> str:
    """"claude" or "codex", when the person gave setup that one answer
    (deploy/models.sh); '' for both, or for none that can be read."""
    try:
        path = Path(os.environ.get("EA_MODELS_FILE") or Path.home() / ".local/share/ea-system/models")
        said = path.read_text(encoding="utf-8").split()
    except (OSError, ValueError):
        return ""
    return said[0] if len(said) == 1 and said[0] in ("claude", "codex") else ""


def _models_watched() -> list[str] | None:
    """The hosted models whose sign-in counts here (model_routing.watched:
    the ones set up, and one that lost its sign-in while it is still in
    use); [] when this computer shows none, and None when the owner's
    record of them is not usable (the `model routing` row has the reason)."""
    import model_routing as mr
    try:
        up = mr.watched()
        # With no record and no program found, it names every model: it says
        # that nothing is known.
        if up == list(mr.REGISTRY) and not mr.set_up_marks() and not any(mr.hosted_ready().values()):
            return []
        return up
    except mr.SetUpUnread:
        return None


def _without(model: str, name: str) -> str:
    """The end of a lost sign-in's fix, for a person who has another model."""
    if _in_container():
        return f". You do not use {name}? Then run setup again and pick the other one: {CONTAINER_SETUP}"
    return f". You do not use {name}? Then run: " + shlex.join(
        [sys.executable, str(REPO / "preprocessor/model_routing.py"), "set-up", "--remove", model])


def check_model_logins(home: Path, ea_dir: Path):
    """The program and the sign-in of each hosted model that is set up here,
    and of no other. With none set up nothing can answer, which is one FAIL
    with the ways to add one, or with the one way the person picked."""
    up = _models_watched()
    if up is None:
        return
    if not up:
        fail(NO_MODEL, "no model is set up on this computer, so nothing can answer you",
             {"claude": f"add Claude: {_add_model('claude')}", "codex": f"add Codex: {_add_model('codex')}"}.get(
                 _model_picked(),
                 f"add the one you have an account for: {CONTAINER_SETUP}" if _in_container() else
                 f"add the one you have an account for. Claude: {ADD_CLAUDE}. Codex: {ENABLE_CODEX}"))
        return
    if "claude" in up:
        check_ea_bot_claude(home, others=[m for m in up if m != "claude"])
        check_claude_token_copies(home, ea_dir)
        check_owner_claude()
    if "codex" in up:
        check_ea_bot_codex(others=[m for m in up if m != "codex"])
        check_owner_codex()


def check_ea_bot_codex(others: list[str] | tuple = ()):
    """ea-bot's own Codex: its program starts, and its sign-in works
    (preprocessor/codex_login.py: the program's own word, and whether the
    last run was turned away). Asked as ea-bot, whose sign-in it is. With
    `others` set up here, the fix also says how to go without Codex."""
    import codex_login as cl
    name = "ea-bot: Codex program"
    version = cl.program_version(cl.ASSISTANT)
    if not version:
        if _as_ea_bot("true") is None:
            warn(name, "cannot test as ea-bot: sudo asks for a password")
        else:
            fail(name, "ea-bot's Codex does not start",
                 "build the image again: docker compose build" if _in_container() else ENABLE_CODEX)
        return
    import update_status
    st = update_status.load_status(_private_dir())
    kept = st.get("codex") if isinstance(st.get("codex"), dict) else {}
    own = cl.program_version(cl.OWNER)
    if kept.get("why"):
        warn(name, f"{version}; {kept['why']}", ENABLE_CODEX)
    elif cl.newer(own, version) and (st.get("mode") != "layout" or st.get("channel") == "off"):
        warn(name, f"{version}, and your own account has {own}. Updates are off here, so nothing brings it",
             ENABLE_CODEX)
    else:
        ok(name, version)
    name = "ea-bot: Codex login"
    found = cl.state(cl.ASSISTANT)
    if found == cl.SIGNED_IN:
        ok(name, "codex login status: logged in")
    elif found == cl.UNKNOWN:
        warn(name, "codex login status gave no answer", f"{cl.sign_in_command(cl.ASSISTANT)}, if Codex does not answer")
    else:
        fail(name, cl.words(cl.ASSISTANT, found) + ", so nothing runs on Codex until it is signed in",
             cl.sign_in_command(cl.ASSISTANT) + (_without("codex", "Codex") if others else ""))


def _works(model: str) -> bool:
    """`model` does the work here. Setup offers its second sign-in in the
    Docker install, also while nothing sorts the mail."""
    import model_routing
    try:
        return model_routing.default_model() == model
    except Exception:  # noqa: BLE001 - the routing check reports a table that cannot be read
        return False


def _claude_sorts() -> bool:
    """Claude sorts the mail while the owner's Codex cannot: it is set up
    here, and your own account is not known to be signed out of it."""
    import claude_cli
    import model_routing
    return bool(model_routing.hosted_ready().get("claude")) and claude_cli.owner_signed_in() is not False


def check_owner_codex():
    """The owner's own Codex, where it has work: it sorts the mail while
    the routing table gives that to Codex (codex_login.owner_used). It has a
    sign-in of its own. Where Claude can, it sorts the mail meanwhile. In
    the Docker install a person may leave that sign-in out: a warning while
    Codex is to sort the mail, else a note where Codex does the work."""
    import codex_login as cl
    if not cl.owner_used():
        if cl.owner_left_out():
            row, why = "codex: sorting mail", "you have no Codex sign-in of your own here, so "
            step = cl.sign_in_command(cl.OWNER)
            if cl.sorts_mail():
                if not _claude_sorts():
                    warn(row, why + "no mail is sorted. Everything else works", step)
            elif _works("codex"):
                info(row, why + f"Codex cannot sort your mail. Everything else works. To sign in: {step}")
        return
    name = "your Codex login"
    found = cl.state(cl.OWNER)
    if found == cl.SIGNED_IN:
        ok(name, "codex login status: logged in (it sorts your mail)")
        return
    instead = _claude_sorts()
    tell = warn if instead else fail
    then = "Claude sorts your mail meanwhile" if instead else "no mail is sorted until it is signed in"
    if not cl.command(cl.OWNER)[0]:
        if sys.platform != "darwin":    # `codex: sorting mail` says it on a Mac
            tell(name, f"your own account has no Codex; {then}",
                 "install Codex for your own account, then: " + cl.sign_in_command(cl.OWNER))
    elif found == cl.UNKNOWN:
        warn(name, "your own Codex did not say whether it is signed in",
             f"{cl.sign_in_command(cl.OWNER)}, if your mail is not sorted")
    else:
        tell(name, f"{cl.words(cl.OWNER, found)}; {then}", cl.sign_in_command(cl.OWNER))


def check_owner_claude():
    """The owner's own Claude in the Docker install, where it has a sign-in
    of its own and a person may leave it out: a warning while Claude is to
    sort the mail, else a note where Claude does the work. On a computer
    that is no container nothing is asked: on a Mac a login is in the
    keychain, which a run over ssh cannot open."""
    import claude_login as cl
    import codex_confined
    if not codex_confined.in_image():
        return
    step = cl.sign_in_command(cl.OWNER)
    if cl.owner_left_out():
        row, why = "claude: sorting mail", "you have no Claude sign-in of your own here, so "
        if cl.sorts_mail():
            warn(row, why + "no mail is sorted. Everything else works", step)
        elif _works("claude"):
            info(row, why + f"Claude cannot sort your mail. Everything else works. To sign in: {step}")
        return
    if not cl.owner_used():
        return
    name = "your Claude login"
    signed_in = cl.state(cl.OWNER)[0]
    if signed_in and cl.owner_refused():
        warn(name, "the last run that sorts your mail was refused for this sign-in, and that mail waits. Did you sign "
             "in again since? Then this ends when the mail is sorted", step)
    elif signed_in:
        ok(name, "claude auth status: logged in (it sorts your mail)")
    elif signed_in is None:
        warn(name, "your own Claude did not say whether it is signed in", f"{step}, if your mail is not sorted")
    else:
        fail(name, "your own Claude, which sorts your mail, is signed out; no mail is sorted until it is signed in",
             step)


def check_ea_bot_claude(home: Path, others: list[str] | tuple = ()):
    """ea-bot's own Claude Code (~/.local/bin/claude, docs/SETUP.md 'The service account'), tested as
    ea-bot because the owner cannot always see into ea-bot's home, and
    ea-bot's login: ~/.claude/.credentials.json, or on macOS, where ea-bot
    has no keychain, a CLAUDE_CODE_OAUTH_TOKEN in ~/.claude/settings.json
    (docs/macos-claude-binary.md). `others` are the other models set up
    here: with one, the fix also says how to go without Claude."""
    own = home / ".local/bin/claude"
    r = _as_ea_bot("test", "-x", str(own))
    if r is None:
        warn("ea-bot: .local/bin/claude", "cannot test as ea-bot: sudo asks for a password")
    elif r.returncode == 0:
        ok("ea-bot: .local/bin/claude")
    else:
        fail("ea-bot: .local/bin/claude", "missing (the Claude CLI for the ea-bot user)",
             f"sudo -u ea-bot env HOME={home} bash -c 'curl -fsSL https://claude.ai/install.sh | bash' "
             "(ea-bot's own install; docs/SETUP.md 'The service account')")
    probe = ("import json,sys; d=json.load(open(sys.argv[1])); "
             "print('yes' if (d.get('env') or {}).get('CLAUDE_CODE_OAUTH_TOKEN') else 'no')")
    import claude_login
    login_fix = claude_login.sign_in_command(claude_login.ASSISTANT, str(own))
    if sys.platform == "darwin":
        login_fix += (" in a terminal: a link to approve, then the code and the token "
                      "(docs/macos-claude-binary.md)")
    without = _without("claude", "Claude") if others else ""
    # The CLI's own answer first: a credentials file can exist with its
    # tokens wiped, which the file test below would still pass.
    if r is not None and r.returncode == 0:
        s = _as_ea_bot("env", f"HOME={home}", str(own), "auth", "status")
        state = _login_state(s.stdout) if s is not None else None
        if state is True:
            ok("ea-bot: Claude login", "claude auth status: logged in")
            return
        if state is False:
            t = _as_ea_bot("/usr/bin/python3", "-c", probe, str(home / ".claude/settings.json"))
            if t is not None and t.stdout.strip() == "yes":
                ok("ea-bot: Claude login", "CLAUDE_CODE_OAUTH_TOKEN in .claude/settings.json (renew yearly)")
            else:
                fail("ea-bot: Claude login",
                     "claude auth status: not logged in (every lane answers 'Not logged in')",
                     login_fix + without)
            return
    r = _as_ea_bot("test", "-e", str(home / ".claude/.credentials.json"))
    if r is not None and r.returncode == 0:
        ok("ea-bot: Claude login", ".claude/.credentials.json")
        return
    t = _as_ea_bot("/usr/bin/python3", "-c", probe, str(home / ".claude/settings.json"))
    if t is not None and t.stdout.strip() == "yes":
        ok("ea-bot: Claude login", "CLAUDE_CODE_OAUTH_TOKEN in .claude/settings.json (renew yearly)")
    elif r is None or t is None:
        warn("ea-bot: Claude login", "cannot check as ea-bot (sudo asks for a password)")
    else:
        fail("ea-bot: Claude login", "neither .claude/.credentials.json nor a token in .claude/settings.json",
             login_fix + without)


TOKEN_KEY = "CLAUDE_CODE_OAUTH_TOKEN"


def _fingerprint(token: str) -> str:
    """A short SHA-256 prefix of a token: enough to tell two copies apart,
    never printed or logged."""
    import hashlib
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def _owner_token_copies(ea_dir: Path) -> dict[str, str]:
    """The fingerprint of each CLAUDE_CODE_OAUTH_TOKEN line in the owner's
    own env files (bot.env, secrets.env, a readable legacy .env.secrets),
    by file name. The owner reads only its own files; a value never leaves
    this function."""
    ot = _owner_trust()
    out: dict[str, str] = {}
    for name, path, check_dir in (
            ("bot.env", _private_dir() / "bot.env", True),
            (ot.SECRETS_FILE, _private_dir() / ot.SECRETS_FILE, True),
            (ot.LEGACY_SECRETS_FILE, ea_dir / ot.LEGACY_SECRETS_FILE, False)):
        try:
            data = ot.read_owner_file(path, check_dir=check_dir)
        except (OSError, ot.OwnerTrustError):
            continue
        tok = ot.parse_env(data.decode("utf-8", errors="replace"), keys=(TOKEN_KEY,)).get(TOKEN_KEY)
        if tok:
            out[name] = _fingerprint(tok)
    return out


def check_claude_token_copies(home: Path, ea_dir: Path):
    """A copy of ea-bot's Claude token in the owner's env files is forwarded
    to nothing: every call signs in from ea-bot's .claude/settings.json. The
    doctor names each file that holds a leftover copy and says whether it
    differs from ea-bot's, by fingerprint only: no token and no hash is printed.
    ea-bot's answer comes from a probe run as ea-bot, so it is trusted
    for this warning line and nothing else."""
    try:
        copies = _owner_token_copies(ea_dir)
    except Exception:
        return
    if not copies:
        return
    probe = ("import hashlib,json,sys; d=json.load(open(sys.argv[1])); "
             "t=(d.get('env') or {}).get('CLAUDE_CODE_OAUTH_TOKEN') or ''; "
             "print(hashlib.sha256(t.encode()).hexdigest()[:12] if t else 'none')")
    r = _as_ea_bot("/usr/bin/python3", "-c", probe, str(home / ".claude/settings.json"))
    theirs = (r.stdout.strip() if r is not None and r.returncode == 0 else "") or None
    if theirs and not re.fullmatch(r"[0-9a-f]{12}|none", theirs):
        theirs = None
    for name, fp in copies.items():
        if theirs == "none" or theirs is None:
            same = ("; ea-bot's .claude/settings.json holds no token" if theirs == "none" else "")
        elif theirs == fp:
            same = "; it is the same token as the one in ea-bot's .claude/settings.json"
        else:
            same = "; it DIFFERS from the one in ea-bot's .claude/settings.json"
        warn(f"ea-bot: second Claude token copy ({name})",
             f"{TOKEN_KEY} is set in {name}; it is unused (every call signs in from ea-bot's "
             f".claude/settings.json){same}",
             f"remove the {TOKEN_KEY} line from {name} (docs/macos-claude-binary.md)")


_LOGIN_HINTS = ("login", "log in", "logged in", "api key", "api_key", "anthropic_api_key",
                "authenticat", "credential")
PROBE_PROMPT = "Reply with the word OK."


def check_claude_probe():
    """One Haiku call as ea-bot with the lanes' own flags (claude_cli):
    proves `claude -p` still runs on the subscription login. Opt-in
    (--probe-claude) because it spends a call. Claude Code's docs say
    --bare becomes the default for -p, and a bare run reads no
    subscription login; this is the check that notices."""
    name = "claude -p probe"
    try:
        home = _resident_home()
    except KeyError:
        fail(name, "no ea-bot user", "sudo bash scripts/install/setup-ea-user.sh")
        return
    own = home / ".local/bin/claude"
    r = _as_ea_bot("test", "-x", str(own))
    if r is None:
        warn(name, "cannot run as ea-bot: sudo asks for a password")
        return
    claude_bin = str(own) if r.returncode == 0 else "claude"
    import claude_cli
    args = claude_cli.apply(
        ["-p", PROBE_PROMPT, "--model", "haiku", "--tools", "", "--strict-mcp-config",
         "--no-session-persistence", "--output-format", "json"],
        claude_bin=claude_bin, as_ea_bot=True)
    flags = args[:args.index("-p")]
    try:
        no_connectors = [f"{k}={v}" for k, v in claude_cli.no_connector_env(args).items()]
        p = subprocess.run(["sudo", "-n", "-u", "ea-bot", "env", f"HOME={home}", *no_connectors,
                            claude_bin, *args],
                           capture_output=True, text=True, timeout=180, cwd="/",
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        fail(name, f"the call did not finish: {e}")
        return
    out = (p.stdout or "") + "\n" + (p.stderr or "")
    try:
        data = json.loads(p.stdout[p.stdout.find("{"):p.stdout.rfind("}") + 1])
    except ValueError:
        data = {}
    answer = str(data.get("result") or "")
    if p.returncode == 0 and not data.get("is_error") and "ok" in answer.lower():
        ok(name, "the subscription login answers"
           + (f" (flags: {' '.join(flags)})" if flags else ""))
        return
    low = out.lower()
    if any(h in low for h in _LOGIN_HINTS):
        fail(name, "claude -p no longer reads the subscription login (the --bare default)",
             "add the CLI's bare-mode opt-out flag to login_flags in the owner's private "
             "claude.json (preprocessor/claude_cli.py), or update the CLI")
    else:
        fail(name, f"rc={p.returncode}: {' '.join(out.split())[:160]}")


CODEX_CLI = "preprocessor/codex_cli.py"


def _codex_probe(name: str, cmd: list[str], sign_in: str, tell) -> None:
    """One probe's row: PASS on an answer, else `tell` with the reason. A
    sign-in that is gone names the command that puts it back."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=200, stdin=subprocess.DEVNULL, cwd="/")
    except (OSError, subprocess.TimeoutExpired) as e:
        tell(name, f"the probe did not finish: {e}")
        return
    out = " ".join(((p.stdout or "") + " " + (p.stderr or "")).split())[:160]
    if p.returncode == 0:
        ok(name, out or "codex answers")
        return
    import hosted_failure as hf
    kind = hf.kind(out)
    if kind in (hf.LIMIT, hf.BUSY, hf.TIMEOUT):
        what, can = hf.workspace_spent(out)
        warn(name, f"rc={p.returncode}: {out}", (f"the workspace {what}; its owner {can}" if what
             else "nothing to do: it passes by itself") + ". Then probe again")
    else:
        tell(name, f"rc={p.returncode}: {out}",
             sign_in if kind == hf.SIGN_IN else "the script's own output says what is missing")


def check_codex_probe():
    """One short call on each Codex that has work here (--probe-codex, since
    each spends a call): ea-bot's, by `codex_cli.py probe` as ea-bot, and
    the owner's own where it sorts the mail, by `hosted_text.py probe
    --as-owner`. A failed probe of a Codex that is set up is a FAIL; where
    Codex is not set up there is nothing to prove, which is a WARN.
    EA_CODEX_CLI names a script to probe in ea-bot's place (the tests)."""
    name = "codex probe"
    stand_in = os.environ.get("EA_CODEX_CLI")
    path = Path(stand_in or str(REPO / CODEX_CLI))
    if not path.exists():
        warn(name, f"{path} is not in this tree; nothing to probe")
        return
    if stand_in:
        _codex_probe(name, [sys.executable, stand_in, "probe"], "codex login --device-auth", warn)
        return
    if "codex" not in (_models_watched() or []):
        warn(name, "Codex is not set up here; nothing to probe", f"to add it: {_add_model('codex')}")
        return
    import codex_harness
    import codex_login as cl
    if _as_ea_bot("true") is None:
        warn(name, "cannot run as ea-bot: sudo asks for a password", "sudo -v, then run the doctor again")
    else:
        _codex_probe(name, codex_harness._bot_env() + ["python3", str(codex_harness.BOT_TREE / CODEX_CLI), "probe"],
                     cl.sign_in_command(cl.ASSISTANT), fail)
    if cl.owner_used() and cl.command(cl.OWNER)[0]:
        _codex_probe("codex probe (your own account)",
                     [sys.executable, str(REPO / "preprocessor/hosted_text.py"), "probe", "--as-owner"],
                     cl.sign_in_command(cl.OWNER), warn if _claude_sorts() else fail)


def check_codex_confined():
    """On a Mac where ea-bot has Codex: a command in Codex's own sandbox
    writes only in its folder and has no network
    (preprocessor/codex_confined.py, run as ea-bot; no model call). Nothing
    else confines a Codex turn there, so a check that does not pass FAILs.
    Where ea-bot has no Codex: WARN when a task is set to Codex, else no
    row. In a container _check_codex_confined_container has the row. No row
    on a computer with Linux, where the system itself makes the sandbox."""
    if _in_container():
        _check_codex_confined_container()
        return
    if sys.platform != "darwin":
        return
    name = "codex: sandbox"
    sys.path.insert(0, str(REPO / "preprocessor"))
    try:
        home = _resident_home()
        import codex_harness
        bin_path = ":".join(codex_harness.resident_path())
    except (KeyError, ImportError):
        return
    there = _as_ea_bot("test", "-x", str(home / ".local/bin/codex"))
    if there is None:
        warn(name, "not checked: sudo asks for a password", "sudo -v, then run the doctor again")
        return
    back = shlex.join([sys.executable, str(REPO / "preprocessor/model_routing.py"), "set-hosted"])
    back = (f"{back} claude (a task set to Codex on its own needs also: {back} --clear-task <task>, "
            "or Claude on the Settings page)")
    try:
        import model_routing
        claude = "claude" in model_routing.set_up()
    except Exception:  # the reason has its own row
        claude = True
    if there.returncode != 0:
        try:
            on_codex = [t for t in model_routing.TASKS if t not in model_routing.TURN_TASKS
                        and model_routing.harness_of(model_routing.asked_model(t)) in model_routing.MAC_OWN_COPY]
            instead = model_routing.first_set_up("chat")
        except Exception as e:
            warn(name, f"ea-bot has no Codex, and the model choice is unreadable: {e}")
            return
        if on_codex:
            does = (f"{model_routing.MODEL_NAMES[instead]} does that work until it has"
                    if model_routing.harness_of(instead) not in {"", *model_routing.MAC_OWN_COPY}
                    else "That work fails: no other model is set up here")
            warn(name, f"ea-bot has no Codex, and Codex is the choice for: {', '.join(on_codex)}. {does}",
                 f"put Codex on ea-bot's account: {ENABLE_CODEX}"
                 + (f". Or give the work to Claude: {back}" if claude else ""))
        return
    script = home / "ea-system/preprocessor/codex_confined.py"
    said, why = _codex_check_answer(home, bin_path)
    if said is None:
        warn(name, f"the check gave no answer: {why}",
             f"sudo -u ea-bot env HOME={home} PATH={bin_path} python3 {script} check")
        return
    detail = said["detail"]
    if said["ok"]:
        ok(name, detail)
        _check_codex_sorts_mail()
    else:
        fail(name, detail,
             (f"put Claude back: {back}. Then update macOS and Codex and run: " if claude
              else "update macOS and Codex, then run: ")
             + f"{ENABLE_CODEX} (it puts in a Codex that passes, and "
             "takes one whose commands get out of the sandbox off ea-bot's account)"
             + ("" if claude else ". Nothing else is set up here to do the work until then. "
                f"To add Claude: {ADD_CLAUDE}"))


def _codex_check_answer(home: Path, bin_path: str) -> tuple[dict | None, str]:
    """(the answer of codex_confined.py check as ea-bot, ""), or (None, why)."""
    script = home / "ea-system/preprocessor/codex_confined.py"
    r = _as_ea_bot("env", f"HOME={home}", f"PATH={bin_path}", "python3", str(script), "check")
    try:
        said = json.loads(r.stdout)
        return {"ok": said["ok"] is True, "detail": str(said["detail"])}, ""
    except (AttributeError, ValueError, KeyError, TypeError):
        return None, " ".join(r.stderr.split())[-160:] if r is not None else "it did not finish"


def _check_codex_confined_container():
    """In a container where Codex is in use or picked: its sandbox holds in
    this one, which has the settings of the others that run turns
    (deploy/docker/codex.yaml), and the entrypoint's own check at the start
    passed. No turn of Codex runs without both, so a miss FAILs, with what to
    change by its cause. No row where only Claude is used."""
    if _model_picked() == "claude" or (not _model_picked() and "codex" not in (_models_watched() or [])):
        return
    name = "codex: sandbox"
    sys.path.insert(0, str(REPO / "preprocessor"))
    try:
        import codex_confined
        import codex_harness
        said, why = _codex_check_answer(_resident_home(), ":".join(codex_harness.resident_path()))
    except (KeyError, ImportError) as e:
        said, why = None, str(e)
    if said is None:
        fail(name, f"the check gave no answer, so no work runs on Codex: {why}", CONTAINER_SETUP)
    elif not said["ok"]:
        fail(name, f"{said['detail']}. No work runs on Codex until this passes",
             f"{codex_confined.what_to_do(said['detail'])} Then run: {codex_confined.start_again()}")
    elif codex_confined.container_refusal():
        fail(name, "it holds now, and it was not shown at this container's start, so no work runs on Codex",
             codex_confined.start_again())
    else:
        ok(name, said["detail"])


def login_before_root_step(ea_dir: Path) -> bool:
    """True, with its one FAIL, when the root step has linked ~/.ea into
    ea-bot's home and the settings there open to group ea but not to this
    login: a login made before the step has not joined the group. Every
    check that reads ~/.ea would then call something missing that is there."""
    if not ea_dir.is_symlink():
        return False
    try:
        gid = grp.getgrnam("ea").gr_gid
        tree = Path(os.path.realpath(ea_dir))
        for d, bits, need in ((tree.parent, 0o010, os.X_OK), (tree, 0o010, os.X_OK),
                              (tree / "config", 0o050, os.R_OK | os.X_OK)):
            st = d.stat()
            if os.access(d, need):
                continue
            if st.st_gid != gid or st.st_mode & bits != bits:
                return False  # closed to group ea too: check_users_and_dirs has the row
            break
        else:
            return False
    except (KeyError, OSError):
        return False
    me = pwd.getpwuid(os.getuid()).pw_name
    join = (f"sudo dscl . -append /Groups/ea GroupMembership {me}" if sys.platform == "darwin"
            else f"sudo usermod -aG ea {me}")
    fail("this login", f"it cannot open the settings in {ea_dir}/config, which open only to a "
         "login made after the root step; the other checks wait for that login",
         "log out of the computer (closing the terminal is not enough), log in again and run "
         f"this check again. If `id -nG {me}` does not name ea after that, run {join}, then log "
         "out and in once more")
    return True


def _check_codex_sorts_mail():
    """On a Mac where Codex is the choice for sorting mail: WARN when the
    owner's own Codex is not the program that passed the setup step's check
    (after an update of Codex, for one). Claude then sorts the mail where
    it is set up; else no mail is sorted."""
    try:
        import hosted_text
        import model_routing
        if model_routing.harness_of(model_routing.hosted_model("tagging")) not in model_routing.MAC_OWN_COPY:
            return
        exe = hosted_text.owner_binary()
        if exe and hosted_text.owner_checked(exe):
            return
        sorts = "Claude sorts your mail" if model_routing.fallback("codex") else "No mail is sorted until it passes"
    except Exception as e:
        warn("codex: sorting mail", f"not checked: {type(e).__name__}: {e}")
        return
    step = f"bash {shlex.quote(str(REPO / 'deploy/enable-codex.sh'))}"
    warn("codex: sorting mail",
         (f"your Codex ({exe}) is not the one that passed the check, or it changed since" if exe
          else "your own account has no Codex") + f". {sorts}",
         f"check it: EA_CODEX_BIN={shlex.quote(exe)} {step}" if exe else f"install Codex, then run: {step}")


def _closed(d: Path) -> str:
    """Why this login cannot list and enter a directory that is there, ""
    when it can or there is none. A file in a closed one is not missing."""
    try:
        os.listdir(d)
        os.stat(os.path.join(d, "."))
    except (FileNotFoundError, NotADirectoryError):
        return ""
    except OSError as e:
        return e.strerror or str(e)
    return ""


def check_users_and_dirs(ea_dir: Path):
    try:
        pw = pwd.getpwnam("ea-bot")
        home = _resident_home()
        try:
            open_bits = home.stat().st_mode & 0o007
        except OSError:
            open_bits = 0
        if open_bits:
            warn("ea-bot user", f"uid {pw.pw_uid}, home {home} is open to other local users "
                                f"(mode {home.stat().st_mode & 0o777:o})",
                 f"sudo chmod 750 {home} (owner ea-bot, group ea)")
        else:
            ok("ea-bot user", f"uid {pw.pw_uid}, home {home}")
        if (home / "ea-system").exists():
            ok("ea-bot: ea-system")
        else:
            fail("ea-bot: ea-system", "missing (the deployed copy every lane runs)",
                 "run scripts/install/setup-ea-user.sh, then scripts/deploy.sh (or commit once: the post-commit hook deploys)")
        check_model_logins(home, ea_dir)
    except KeyError:
        fail("ea-bot user", "no such user",
             "sudo bash scripts/install/setup-ea-user.sh (creates the user, group ea, sudoers, dirs)")
        for rel in ("config", "auth"):
            p = ea_dir / rel
            why = _closed(p)
            if not why:
                continue
            try:
                st = p.stat()
                by_mode = st.st_uid == os.geteuid() and (st.st_mode & 0o500) != 0o500
            except OSError:  # a directory on the way is the closed one
                by_mode = False
            fail(f"dir: ~/.ea/{rel}", f"this login cannot open it ({why}); the checks of its files wait",
                 f"chmod 750 {p}" if by_mode else
                 f"check the owner and the modes on the way: ls -ld {ea_dir}/ {p}/")
        return
    me = pwd.getpwuid(os.getuid()).pw_name
    groups = subprocess.run(["id", "-nG", me], capture_output=True, text=True).stdout.split()
    if "ea" in groups:
        ok("owner in group ea", me)
    else:
        fail("owner in group ea", f"{me} is not in group ea",
             f"sudo usermod -aG ea {me}; log out and in")
    for rel, mode_ok, fix in (("config", lambda m: (m & 0o050) == 0o050, "chmod 750 ~/.ea/config; chgrp ea"),
                              ("state", lambda m: (m & 0o070) == 0o070 and (m & stat.S_ISGID), "chmod 2775 ~/.ea/state; chgrp ea"),
                              ("logs", lambda m: m & 0o070, "chmod 2775 ~/.ea/logs; chgrp ea"),
                              ("auth", lambda m: m & 0o050, "chmod 750 ~/.ea/auth; chgrp ea")):
        p = ea_dir / rel
        try:
            m = p.stat().st_mode & 0o7777
        except (FileNotFoundError, NotADirectoryError):
            fail(f"dir: ~/.ea/{rel}", "missing", f"mkdir -p {p}; {fix}")
            continue
        except OSError as e:
            fail(f"dir: ~/.ea/{rel}", f"this login cannot reach it: {e.strerror or e}",
                 f"check the modes and the group on the way: ls -ld {ea_dir}/ {p}")
            continue
        why = _closed(p)
        if why and (m & 0o550) == 0o550:  # the mode is right, so the fix is not a chmod
            fix = f"check the group and the access list: ls -ld {p}; id -nG"
        (ok if mode_ok(m) and not why else fail)(
            f"dir: ~/.ea/{rel}", f"mode {oct(m)}" + (f"; this login cannot open it ({why})" if why else ""), fix)


def _private_dir() -> Path:
    """The owner-only private dir (EA_PRIVATE_DIR, default
    ~<owner>/.ea-private), read the way the bot reads it."""
    try:
        from chat import private_dir
        return private_dir()
    except Exception:
        import owner_trust
        return owner_trust.private_dir()


# Stores the bot reads at click time; they live in the private dir, out of
# the LLM user's reach.
PRIVATE_STORES = ("button-payloads.json", "draft-confirmations.json")
WEBHOOKS = "slack_webhooks.json"


def _config_file(cfg: Path, name: str) -> Path:
    """Where a config file is read from: the webhook file from the private
    dir when it is there (as chat_notify reads it), everything else from
    ~/.ea/config."""
    if name == WEBHOOKS:
        private = _private_dir() / name
        if private.exists():
            return private
    return cfg / name


def check_private(ea_dir: Path):
    """The private dir is owner-only; the click-time stores and the webhook
    file live there and not in ea-bot's reach."""
    priv = _private_dir()
    me = pwd.getpwuid(os.getuid()).pw_name
    if not priv.exists():
        fail("private dir", f"{priv} missing",
             f"start the bot once (it creates {priv} 0700), or mkdir -m 700 {priv}")
    else:
        st = priv.stat()
        mode = st.st_mode & 0o777
        owner = pwd.getpwuid(st.st_uid).pw_name
        good = mode == 0o700 and st.st_uid == os.getuid()
        (ok if good else fail)("private dir", f"{priv} mode {oct(mode)} owner {owner}",
                               f"chmod 700 {priv}; chown {me} {priv}")
    state = ea_dir / "state"
    for name in PRIVATE_STORES:
        stale = state / name
        if stale.exists():
            warn(f"private store: {name}", f"a stale copy remains in {state}",
                 f"the bot reads {priv / name}; sudo -u ea-bot rm {stale}")
        else:
            ok(f"private store: {name}", "not in ~/.ea/state")
    if CHAT_FRONTEND == "slack":
        in_priv = (priv / WEBHOOKS).exists()
        in_cfg = os.path.exists(ea_dir / "config" / WEBHOOKS)
        if _closed(ea_dir / "config"):  # check_users_and_dirs has the row
            if in_priv:
                ok(f"webhooks: {WEBHOOKS}", "in the private dir")
        elif in_priv and not in_cfg:
            ok(f"webhooks: {WEBHOOKS}", "in the private dir only")
        elif in_priv:
            warn(f"webhooks: {WEBHOOKS}", "a copy remains in ~/.ea/config",
                 f"sudo -u ea-bot rm {ea_dir / 'config' / WEBHOOKS}")
        else:
            fail(f"webhooks: {WEBHOOKS}", "not in the private dir",
                 f"cp {ea_dir / 'config' / WEBHOOKS} {priv / WEBHOOKS}; chmod 600 "
                 f"{priv / WEBHOOKS}; sudo -u ea-bot rm {ea_dir / 'config' / WEBHOOKS}")


def check_pause(ea_dir: Path) -> None:
    """Whether a chat message starts a turn and a scheduled run starts,
    read as the bot and the launchers read it: a FAIL for each file that
    cannot tell whether the assistant is paused, which stops both, and a
    WARN for a pause that was set. A mode with no chat has scheduled runs
    only."""
    name = "chat pause" if NEEDS_CHAT else "pause"
    stops = ("no chat message is answered and " if NEEDS_CHAT else "") + "no scheduled run starts"
    try:
        import ea_config
        paused, problems = ea_config.pause_state(ea_dir / "config" / "ea-config.json")
    except Exception as e:
        fail(name, f"the pause cannot be read, so {stops}: {type(e).__name__}: {e}",
             "python3 preprocessor/policy_switches.py show")
        return
    for p in problems:
        fail(f"{name}: {p.file}", f"{stops}: {p}", p.fix)
    if paused:
        warn(name, f"the assistant is paused, so {stops}",
             "python3 preprocessor/policy_switches.py resume")
    elif not problems:
        ok(name, "not paused")


def check_config(ea_dir: Path):
    cfg = ea_dir / "config"
    if _closed(cfg):
        return  # check_users_and_dirs has the row
    for name in REQUIRED_CONFIG:
        p = _config_file(cfg, name)
        if not p.exists():
            fail(f"config: {name}", "missing", f"cp {REPO}/config/{name} {p}; then edit (docs/SETUP.md 'Config files')")
            continue
        if name.endswith(".json"):
            good, why = _json_ok(p)
            if not good:
                fail(f"config: {name}", why, "fix the JSON")
                continue
        ok(f"config: {name}")
    for name in OPTIONAL_CONFIG:
        p = _config_file(cfg, name)
        (ok if p.exists() else info)(f"config (optional): {name}",
                                     "" if p.exists() else "absent; defaults apply",
                                     f"cp {REPO}/config/{name} {p} to customise")
    eac = cfg / "ea-config.json"
    if eac.exists():
        try:
            d = json.loads(eac.read_text())
            ack = d.get("acknowledged") if isinstance(d.get("acknowledged"), dict) else {}
            when = str(ack.get("responsibility") or "")
            (ok if when else warn)("responsibility notice",
                                   f"acknowledged {when}" if when else "not acknowledged",
                                   "read 'Your responsibility' in README.md, then run "
                                   "./scripts/install/setup.sh --profile <name> --acknowledged")
        except Exception:
            pass
    prof = cfg / "user-profile.json"
    if prof.exists():
        try:
            d = json.loads(prof.read_text())
            missing = [k for k in ("name", "email") if not d.get(k) or d.get(k) in PLACEHOLDERS]
            (ok if not missing else fail)("profile: name and email", ", ".join(missing),
                                          "fill in ~/.ea/config/user-profile.json")
        except Exception:
            pass
    sp = cfg / "scheduling-preferences.json"
    if sp.exists():
        try:
            d = json.loads(sp.read_text())
            cal = (d.get("ea_managed_calendar") or {}).get("calendar_id", "")
            miss = fail if NEEDS_CALENDAR else warn
            (ok if cal else miss)("EA-Managed calendar",
                                  "configured" if cal else "no calendar_id"
                                  + ("" if NEEDS_CALENDAR else "; optional on this profile"),
                                  "docs/SETUP.md 'The EA-Managed calendar': create it and record its id")
            # The mediator trusts only the owner-private copy of that id;
            # without it every hold and the reconciler's writes are refused.
            if cal:
                sys.path.insert(0, str(REPO / "preprocessor"))
                import owner_trust
                if owner_trust.is_owner_process():
                    priv = owner_trust.private_dir() / owner_trust.CALENDARS_FILE
                    try:
                        owner_doc = json.loads(owner_trust.read_owner_file(priv))
                        owner_cal = owner_doc.get("ea_managed_calendar_id", "")
                    except FileNotFoundError:
                        owner_doc, owner_cal = {}, None
                    seed = "python3 preprocessor/owner_trust.py seed --calendar"
                    if owner_cal is None:
                        miss("EA-Managed calendar (owner copy)", f"{priv} missing", seed)
                    elif owner_cal != cal:
                        fail("EA-Managed calendar (owner copy)",
                             "differs from scheduling-preferences.json",
                             f"fix {priv} or the config so they agree")
                    else:
                        ok("EA-Managed calendar (owner copy)", "matches")
                    if owner_cal and not owner_doc.get("ea_managed_account"):
                        # No hold is written without it: the account
                        # never comes from the resident's config.
                        fail("EA-Managed calendar (owner account)",
                             f"{priv} names no ea_managed_account, so no hold is written there",
                             seed + " --calendar-account <the Google account that holds it>")
        except Exception:
            pass
    vc = REPO / "tests" / "validate_config.py"
    if vc.exists():
        r = subprocess.run([sys.executable, str(vc)], capture_output=True, text=True,
                           env=dict(os.environ, EA_DIR=str(ea_dir)))
        (ok if r.returncode == 0 else warn)("validate_config.py", (r.stdout or r.stderr).strip().splitlines()[-1][:120]
                                            if (r.stdout or r.stderr).strip() else "",
                                            "python3 tests/validate_config.py and fix the placeholders it names")


def check_install_overlay(ea_dir: Path):
    """The install overlay (preprocessor/install_overlay.py): rendered into
    config, and the same text beside CLAUDE.md in the tree the chat lanes
    run in. Without it the lanes lose the install's own facts."""
    rendered = ea_dir / "config" / "CLAUDE.install.md"
    if _closed(rendered.parent):
        return  # check_users_and_dirs has the row
    try:
        home = _resident_home()
    except KeyError:
        home = None
    # ea-bot runs the render from its own deployed tree: it cannot read a
    # checkout in the owner's home. Before the ea-bot user exists the
    # config directory is the owner's, and the owner renders it directly.
    code = home / "ea-system" if home else REPO
    if home is None:
        render = f"python3 {REPO}/preprocessor/install_overlay.py render (as yourself; the ea-bot user does not exist yet)"
    else:
        # The command the setup docs give (docs/SETUP.md 'The install overlay'); the render
        # finds ea-bot's tree from its passwd home.
        render = f"sudo -u ea-bot /usr/bin/python3 {code}/preprocessor/install_overlay.py render"
    if not rendered.exists():
        warn("install overlay: rendered", "missing", render)
        return
    ok("install overlay: rendered", str(rendered))
    if home is None:
        return
    local = home / "ea-system" / "CLAUDE.local.md"
    install = f"python3 {REPO}/preprocessor/install_overlay.py install --tree {home / 'ea-system'}"
    try:
        same = local.read_text() == rendered.read_text()
    except OSError:
        warn("install overlay: in the lanes' tree", f"{local} missing", install)
        return
    (ok if same else warn)("install overlay: in the lanes' tree",
                           "" if same else "differs from the rendered copy", install)


# The secrets file the owner's processes read first (owner_trust.SECRETS_FILE
# in the owner-private directory). The legacy ~/.ea/.env.secrets is still
# read when it passes the ownership checks, but no fix ever points at it.
SECRETS_NAME = "~/.ea-private/secrets.env"


def _env_fix() -> str:
    """Where ~/.ea/.env comes from on this profile and frontend."""
    graph = ("python3 scripts/install/user_init.py --phase auth (an answers file in the setup skill) writes "
             "the GRAPH_* keys (docs/SETUP.md 'Microsoft Graph app registration')")
    if not NEEDS_CHAT:
        return graph
    if CHAT_FRONTEND == "slack":
        return f"{graph}; the Slack ids go there too (docs/SETUP.md 'The Slack environment files')"
    return f"{graph}; {CHAT_FRONTEND} needs no key there (its settings are the chat block)"


def check_env(ea_dir: Path) -> dict:
    env = _read_env(ea_dir / ".env")
    if not (ea_dir / ".env").exists():
        (fail if NEEDS_CHAT else warn)("~/.ea/.env", "missing", _env_fix())
    for k in REQUIRED_ENV:
        (ok if env.get(k) else fail)(f"env: {k}", "" if env.get(k) else "unset",
                                     "add it to ~/.ea/.env (docs/SETUP.md 'The Slack environment files'); EA_SLACK_OWNER_ID is your Slack member id")
    for k in OPTIONAL_ENV:
        (ok if env.get(k) else info)(f"env (optional): {k}", "" if env.get(k) else "unset; default applies")
    secrets, source = _owner_secrets(ea_dir)
    if source is None:
        (fail if REQUIRED_SECRETS else warn)(
            SECRETS_NAME, "missing",
            f"put the secrets in {SECRETS_NAME}, mode 600, in a 0700 ~/.ea-private owned by you "
            "(docs/SETUP.md 'Secrets'); ea-bot must not be able to read it")
    elif source != _private_dir() / _owner_trust().SECRETS_FILE:
        warn(SECRETS_NAME, f"only the legacy {source} (in ea-bot's tree)",
             f"move its lines to {SECRETS_NAME} (mode 600); sudo bash deploy/harden-permissions.sh "
             "copies them when that file is missing (docs/SETUP.md 'Secrets')")
    else:
        ok(SECRETS_NAME, str(source))
    for k in REQUIRED_SECRETS:
        (ok if secrets.get(k) else fail)(f"secret: {k}", "" if secrets.get(k) else "unset",
                                         f"docs/SETUP.md 'The Slack app' and 'The app-level token'; put the token in "
                                         f"{SECRETS_NAME} (mode 600)"
                                         if k.startswith("SLACK_") else
                                         f"put {k}=... in {SECRETS_NAME} (mode 600)")
    env.update(secrets)
    return env


def _owner_trust():
    import owner_trust
    return owner_trust


def _owner_secrets(ea_dir: Path) -> tuple[dict, Path | None]:
    """The secrets the owner's processes would find, by the owner_trust rule
    without the environment (this shell's environment is not the
    services'): the owner-private secrets.env, then the legacy
    ~/.ea/.env.secrets if it passes the ownership checks. Returns the
    values and the file they came from (None when neither is usable)."""
    ot = _owner_trust()
    priv = _private_dir() / ot.SECRETS_FILE
    legacy = ea_dir / ot.LEGACY_SECRETS_FILE
    for path, check_dir in ((priv, True), (legacy, False)):
        try:
            data = ot.read_owner_file(path, check_dir=check_dir)
        except (OSError, ot.OwnerTrustError):
            continue
        return ot.parse_env(data.decode("utf-8", errors="replace")), path
    return {}, None


def _in_eabot_space(path: str, eabot_home: str | None) -> bool:
    """True when `path`, as written or resolved, lies under ea-bot's home."""
    if not eabot_home:
        return False
    home = os.path.realpath(eabot_home).rstrip("/") + "/"
    raw = eabot_home.rstrip("/") + "/"
    return path.startswith(raw) or os.path.realpath(path).startswith(home)


def _unit_env_files(unit: str) -> list[str] | None:
    """The EnvironmentFile paths systemd loads for `unit`; None when the
    unit is not installed."""
    def show(prop):
        return subprocess.run(["systemctl", "show", "-p", prop, "--value", unit],
                              capture_output=True, text=True).stdout.strip()
    if show("LoadState") in ("", "not-found"):
        return None
    # EnvironmentFiles value: "/a (ignore_errors=no)" one per line
    return re.findall(r"(/\S+?) \(ignore_errors=", show("EnvironmentFiles"))


def check_owner_trust(ea_dir: Path):
    """Each item an owner process trusts, reported as resolving outside
    ea-bot space or passing the ownership checks of
    preprocessor/owner_trust.py (owned by the user running the doctor, not
    a symlink, writable by no other user): the units' environment files,
    the secrets, the chat trust settings, the auth directory, the
    scheduled-send key and the token files. Run it as the owner."""
    try:
        ot = _owner_trust()
    except Exception as e:
        warn("owner trust", f"preprocessor/owner_trust.py not importable: {e}")
        return
    fix_root = "sudo bash deploy/harden-permissions.sh"
    try:
        eabot_home = str(_resident_home())
    except KeyError:
        eabot_home = None

    if shutil.which("systemctl"):
        for unit, label in (("ea-chat-bot", "bot unit"), ("ea-mail-mediator", "mediator unit")):
            name = f"owner trust: {label} environment files"
            paths = _unit_env_files(unit)
            if paths is None:
                continue
            bad = []
            for path in paths:
                if _in_eabot_space(path, eabot_home):
                    bad.append(f"{path} is in ea-bot space (systemd loads it unchecked)")
                    continue
                try:
                    st = os.lstat(path)
                except FileNotFoundError:
                    continue
                if st.st_uid == 0 and not st.st_mode & 0o022 and not stat.S_ISLNK(st.st_mode):
                    continue  # root-owned and writable by root only
                try:
                    ot.check_owner_file(path)
                except ot.OwnerTrustError as e:
                    bad.append(str(e))
            if bad:
                warn(name, "; ".join(bad), fix_root)
            else:
                ok(name, ", ".join(paths) or "none")

    # Metadata only: the checks never need a secret's contents.
    priv_sec = _private_dir() / ot.SECRETS_FILE
    legacy = ea_dir / ot.LEGACY_SECRETS_FILE
    why = []
    source = None
    for path, is_private in ((priv_sec, True), (legacy, False)):
        try:
            if is_private:
                ot.check_owner_dir(path.parent)
            ot.check_owner_file(path)
        except FileNotFoundError:
            continue
        except (OSError, ot.OwnerTrustError) as e:
            why.append(str(e))
            continue
        source = path
        break
    if source == priv_sec:
        ok("owner trust: secrets", f"{priv_sec} (owner-private)")
    elif source == legacy:
        warn("owner trust: secrets", f"only the legacy {legacy} (ea-bot space; passes the ownership checks)",
             fix_root)
    elif why:
        fail("owner trust: secrets", "; ".join(why), fix_root)

    if NEEDS_CHAT:
        chat = _private_dir() / ot.CHAT_FILE
        try:
            block = json.loads(ot.read_owner_file(chat))
            if not isinstance(block, dict):
                raise ot.OwnerTrustError(f"{chat} does not hold a JSON object")
        except FileNotFoundError:
            fail("owner trust: chat settings",
                 "no chat.json in the private dir; the bot and the owner's jobs refuse to "
                 "run the chat frontend until it exists",
                 "python3 preprocessor/owner_trust.py seed --chat (as the owner, at a terminal)")
        except (OSError, ValueError, ot.OwnerTrustError) as e:
            fail("owner trust: chat settings", str(e)[:200], f"fix or recreate {chat} (mode 600)")
        else:
            w = block.get("web") if isinstance(block.get("web"), dict) else {}
            sl = block.get("slack") if isinstance(block.get("slack"), dict) else {}
            ok("owner trust: chat settings",
               f"{chat}: frontend web, public_url {w.get('public_url', '')}, "
               f"login {w.get('tailscale_login', '')}" if block.get("frontend") == "web" else
               f"{chat}: frontend {block.get('frontend', 'slack')}, "
               f"owner {sl.get('owner_user_id', '')}")
            differ = _chat_copy_differs(block, _read_config_chat(ea_dir))
            if differ:
                warn("owner trust: chat settings copy",
                     f"ea-config.json differs from chat.json in {', '.join(differ)} "
                     "(the owner uses chat.json; the resident's copy shapes wording only)",
                     f"edit the chat block of {ea_dir / 'config' / 'ea-config.json'} to match "
                     f"{chat}")

    auth = ea_dir / "auth"
    if not auth.exists():
        return
    try:
        ot.check_owner_dir(auth, allow_private_group=True)
        ok("owner trust: auth dir", f"{auth}: the owner's, writable by no other user")
    except (OSError, ot.OwnerTrustError) as e:
        fail("owner trust: auth dir", str(e)[:200],
             f"a mode only: chmod 750 {auth}. Another user's: never chown it; move it aside, "
             f"make a new one as the owner, sign in again and make a new scheduled-send key "
             f"(docs/SETUP.md 'The deferred-send signing key')")
        return
    if _closed(auth):
        return  # check_users_and_dirs has the row
    key = auth / "scheduled-send-hmac.key"
    if key.exists():
        try:
            ot.check_owner_dir(auth)
            ot.check_owner_file(key)
            ok("owner trust: scheduled-send key", "passes the ownership checks")
        except (OSError, ot.OwnerTrustError) as e:
            fail("owner trust: scheduled-send key", f"{str(e)[:200]} (scheduled sends are held)",
                 f"chmod 600 {key} as the owner; a key another user owns: delete it and make a new one "
                 f"(docs/SETUP.md 'The deferred-send signing key'), never chown it")
    tokens = [auth / n for n in ("msal_token_cache.json", "msal_tokens.json")]
    tokens += sorted(auth.glob("google_token_*.json"))
    # Plain-text tokens an owner plugin's harvest writes (owner_trust.HARVESTED_TOKEN_GLOB).
    harvested = sorted(auth.glob(ot.HARVESTED_TOKEN_GLOB))
    tokens += harvested
    bad = []
    for t in tokens:
        if not t.exists():
            continue
        try:
            ot.check_owner_file(t, allow_private_group=True)
        except (OSError, ot.OwnerTrustError) as e:
            bad.append(str(e))
    if bad:
        fail("owner trust: token files", "; ".join(bad)[:300],
             f"as the owner, chmod 600 the files named in {auth}; a token another user owns: "
             f"delete it and sign in again, never chown it")
    else:
        ok("owner trust: token files", f"{sum(t.exists() for t in tokens)} file(s) pass the ownership checks")
    if harvested:
        mediated = _mediation_on(ea_dir)
        loose = [f"{t.name} {oct(t.lstat().st_mode & 0o777)}" for t in harvested
                 if t.lstat().st_mode & (0o077 if mediated else 0o022)]
        if loose and mediated:
            warn("owner trust: harvested token modes",
                 f"{', '.join(loose)} with mail mediation on; only the owner's mediator reads them",
                 f"{fix_root} (or, as the owner: python3 preprocessor/owner_trust.py token-modes)")
        elif loose:
            fail("owner trust: harvested token modes", f"{', '.join(loose)}: writable by group or others",
                 "python3 preprocessor/owner_trust.py token-modes  (as the owner)")
        else:
            ok("owner trust: harvested token modes",
               f"{len(harvested)} file(s) "
               f"({'mediated' if mediated else 'no mediation: group read for the resident'})")
    # A browser profile (SSO cookies) belongs in the owner-private dir: a
    # browser writes its profile by path for a whole session, which no check
    # made before launch can cover under a directory the resident can rename.
    # Owner plugins keep theirs there; a directory left in auth/ is one an
    # older install kept.
    legacy = sorted(d.name for d in auth.iterdir()
                    if d.is_dir() and not d.is_symlink()
                    and not os.path.lexists(_private_dir() / d.name))
    if legacy:
        warn("owner trust: browser profiles",
             f"{', '.join(legacy)} still under {auth}, a directory the resident can rename",
             f"move each to {_private_dir()} as the owner (the plugin that uses it says how)")
    else:
        ok("owner trust: browser profiles", f"none under {auth}")


def _read_config_chat(ea_dir: Path) -> dict:
    try:
        doc = json.loads((ea_dir / "config" / "ea-config.json").read_text())
    except (OSError, ValueError):
        return {}
    chat = doc.get("chat") if isinstance(doc, dict) else None
    return chat if isinstance(chat, dict) else {}


def _chat_copy_differs(owner: dict, shared: dict) -> list[str]:
    """The keys that shape the resident's wording on which the owner's
    chat.json and the ea-config.json copy disagree: the frontend and the
    shadow, each read with its default."""
    return [k for k, default in (("frontend", "slack"), ("shadow", ""))
            if (owner.get(k) or default) != (shared.get(k) or default)]


def _mediation_on(ea_dir: Path) -> bool:
    """mail_mediation.mediation_active_for_resident() for this EA tree."""
    try:
        import mail_mediation as mm
        mm.EA_DIR = ea_dir
        mm.CONFIG = ea_dir / "config" / "ea-config.json"
        return bool(mm.mediation_active_for_resident())
    except Exception:
        return True


def _trusted_chat_block() -> dict | None:
    """The owner-private chat.json when it passes the checks, else None."""
    try:
        ot = _owner_trust()
        block = json.loads(ot.read_owner_file(_private_dir() / ot.CHAT_FILE))
    except Exception:
        return None
    return block if isinstance(block, dict) else None


def _graph_auth_sources() -> list[str]:
    """The enabled owner plugins that declare a graph auth source, from the
    owner's lock ([] outside an owner process, which cannot read it)."""
    try:
        import plugin_registry
        return [lp.name for lp in plugin_registry.managed_plugins()
                if any(a.get("kind") == "graph"
                       for a in lp.manifest["capabilities"]["owner_hooks"]["auth_sources"])]
    except Exception:
        return []


def _backends(ea_dir: Path) -> dict:
    """mail.backend, calendar.backend and availability.provider as an owner
    process reads them (native_accounts.backends)."""
    try:
        import native_accounts
        return native_accounts.backends(ea_dir / "config" / "ea-config.json")
    except Exception:
        return {"mail": "graph", "calendar": "graph", "availability": "graph"}


def check_backends(ea_dir: Path, owner: bool | None = None) -> None:
    """mail.backend and calendar.backend against the backends the accounts
    seam has wired (preprocessor/accounts.py): a PASS row for a wired one,
    a FAIL row that says what is and is not supported for any other. The
    values are the ones this process reads: the owner's copy
    (<private dir>/accounts.json) in an owner process, ea-config.json in
    any other. In an owner process a WARN row names each way ea-config.json
    and the owner's copy disagree; the owner's copy is what intake reads. An
    owner's copy that cannot be read is a FAIL row under that name, alone:
    nothing is read by any backend then."""
    try:
        import accounts
        cfg = ea_dir / "config" / "ea-config.json"
        owner = accounts.is_owner() if owner is None else owner
        stopped = accounts.unreadable_line(owner=owner)
        if stopped:
            rec("FAIL", "backend choice", f"{stopped} ({'; '.join(accounts.disagreements(cfg))})",
                "run setup again, or python3 preprocessor/accounts.py set --mail <graph|gmail|macos> "
                "[--mail-account <address>] --calendar <graph|google|macos>")
            return
        b = dict(_backends(ea_dir))
        for kind in ("mail", "calendar"):
            b[kind] = accounts.configured(kind, owner=owner, config_path=cfg)
        rows = accounts.doctor_rows(b)
        diffs = accounts.disagreements(cfg) if owner else []
    except Exception as e:
        warn("mail and calendar backend", f"check failed: {e}")
        return
    for r in rows:
        rec(r["status"], r["name"], r["detail"], r["fix"])
    if diffs:
        warn("backend choice", "; ".join(diffs),
             "write the same choice to both copies: python3 preprocessor/accounts.py set "
             "--mail <graph|gmail|macos> [--mail-account <address>] (the owner's copy), then the "
             "same values in ~/.ea/config/ea-config.json")
    elif owner:
        ok("backend choice", "ea-config.json and the owner's copy agree")


def check_owner_identity() -> None:
    """The owner's own copy of his addresses and his institution's domains
    (preprocessor/owner_identity.py) against user-profile.json, in an owner
    process: a WARN row counts the values the profile names that the copy
    does not hold, which no owner process counts as his. The row gives
    counts, never the values: the doctor's output is shared."""
    try:
        import owner_identity
        if not owner_identity._owner():
            return
        rep = owner_identity.report()
    except Exception as e:
        warn("your addresses and domains", f"check failed: {e}")
        return
    show = "python3 preprocessor/owner_identity.py show"
    if rep["refused"]:
        warn("your addresses and domains",
             "your own copy cannot be read, so no address counts as yours and no domain as "
             "internal", f"{show} says why")
        return
    waiting = rep.get("waiting") or {}
    bad = int(rep.get("malformed") or 0)
    if bad:
        warn("your addresses and domains",
             f"user-profile.json holds {bad} entries that are not an address or a domain; they "
             "count for nothing",
             "read ~/.ea/config/user-profile.json in an editor (email, alt_emails, "
             "institution.domains, institution.related_domains) and take them out")
    if waiting:
        n = sum(len(v) for v in waiting.values())
        warn("your addresses and domains",
             f"user-profile.json names {n} address(es) or domain(s) your own copy does not "
             "hold; mail from them does not count as yours or as internal until you accept them",
             f"{show} lists them; python3 preprocessor/owner_identity.py accept --all takes "
             "them all, after you have read the list")
    elif rep["owner"] is not None:
        ok("your addresses and domains", "user-profile.json and your own copy agree")
    else:
        info("your addresses and domains",
             "your own copy is not made yet, so user-profile.json alone decides; the next "
             "scheduled run makes it (python3 preprocessor/owner_identity.py adopt makes it now)")


def check_decision_record() -> None:
    """The owner's own record of what was decided on his items
    (preprocessor/decision_record.py), in an owner process: a WARN row when
    the file cannot be used (it fails the owner checks, does not parse or
    has no start line). Every decision is then read from the rows alone,
    which the assistant account can write. The check makes no file."""
    try:
        import decision_record
        rep = decision_record.check()
    except Exception as e:
        warn("your record of decisions", f"check failed: {e}")
        return
    if not rep.get("active"):
        return
    if rep["ok"]:
        ok("your record of decisions", rep.get("why") or "owner-only, and it reads")
        return
    warn("your record of decisions",
         f"it cannot be used ({rep.get('why')}), so who closed an item is read from the item "
         "alone",
         "python3 preprocessor/decision_record.py check says why; chmod 600 "
         "~/.ea-private/owner-decisions.jsonl fixes a wrong mode")


def _native_app():
    """scripts/native_app.py, beside this file."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("native_app", Path(__file__).resolve().with_name("native_app.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check_native_accounts(ea_dir: Path) -> None:
    """The macOS native-accounts backend (docs/macos-native-accounts.md): one
    PASS row when no backend is macos; else the helper agent, its three
    permissions, the Mail accounts and calendars the scope names, and the
    availability provider. First, where the owner asked for it, whether the
    ready-built app runs and is the one this release names."""
    if sys.platform == "darwin":
        try:
            app = _native_app()
            mac = app.Mac(home=Path.home())
            row = app.doctor_row(mac.status()) if mac.asked() else None
        except Exception as e:
            warn("the Tacitus app", f"check failed: {e}")
        else:
            if row:
                rec(row["status"], row["name"], row["detail"], row["fix"])
    try:
        import native_accounts
        rows = native_accounts.doctor_rows(
            config_path=ea_dir / "config" / "ea-config.json",
            scope_file=_private_dir() / native_accounts.SCOPE_FILE)
    except Exception as e:
        warn("native accounts (macOS)", f"check failed: {e}")
        return
    for r in rows:
        rec(r["status"], r["name"], r["detail"], r["fix"])


def _published_apps():
    """preprocessor/published_apps.py, or None when it cannot load."""
    try:
        import published_apps
        return published_apps
    except Exception:
        return None


def _cached_graph_clients(cache: Path) -> set:
    """The client ids that hold a refresh token in the MSAL cache file."""
    try:
        data = json.loads(cache.read_text())
        return {rt.get("client_id") for rt in (data.get("RefreshToken") or {}).values()
                if isinstance(rt, dict)}
    except Exception:
        return set()


# Microsoft Graph PowerShell's client id, graph_client's default before the
# published app (graph_client.GRAPH_POWERSHELL_CLIENT_ID).
GRAPH_POWERSHELL_CLIENT_ID = "14d82eec-204b-4c2f-b7e8-296a70dab67e"


def graph_sign_in_path(env: dict, cache: Path, sources: list[str]) -> str:
    """Which Microsoft sign-in this install uses, the way graph_client
    picks it: the user's registration (GRAPH_CLIENT_ID), else the project's
    published app, else nothing of its own; an owner plugin's token source
    when there is no MSAL cache."""
    if sources and not cache.exists():
        return f"an owner plugin's token source: {', '.join(sources)} (Option C)"
    cid = env.get("GRAPH_CLIENT_ID", "")
    method = (env.get("GRAPH_AUTH_METHOD") or "").strip().lower()
    if cid:
        if method == "confidential" or (not method and env.get("GRAPH_CLIENT_SECRET")):
            return "your app registration, confidential client (Option A)"
        return f"your app registration, public client (Option B, {method or 'interactive'})"
    pub = _published_apps()
    published = pub.PUBLISHED_GRAPH_CLIENT_ID if pub else ""
    if published:
        held = _cached_graph_clients(cache)
        if GRAPH_POWERSHELL_CLIENT_ID in held and published not in held:
            return ("Microsoft Graph PowerShell's client, from a sign-in before the Tacitus app; "
                    "it stays while its token works")
        return "the Tacitus app, no registration (Option D)"
    return "no app registration of your own (GRAPH_CLIENT_ID unset)"


def check_graph_scopes(cache: Path, env: dict) -> None:
    """The permissions the saved Microsoft sign-in carries beyond the ones
    Tacitus uses (preprocessor/graph_scopes.py): a WARN with counts and
    kinds, never a FAIL, since an owner whose organization granted them
    may not be able to change it, and never a permission's name, so
    --share prints the same line. Read as the owner only; no row in any
    other process."""
    try:
        import graph_scopes
        pub = _published_apps()
        row = graph_scopes.doctor_row(path=cache, configured=env.get("GRAPH_CLIENT_ID", ""),
                                      published=pub.PUBLISHED_GRAPH_CLIENT_ID if pub else "")
    except Exception as e:
        warn("auth: graph sign-in permissions", f"check failed: {str(e)[:160]}")
        return
    if row:
        rec(row[0], "auth: graph sign-in permissions", row[1], row[2])


def google_client_path(auth: Path) -> str:
    """Which Google client signs a new account in: the user's own, the
    project's published one, or "" for neither."""
    pub = _published_apps()
    source = pub.google_client_source(auth / "google_client_secret.json") if pub else (
        "file" if (auth / "google_client_secret.json").exists() else "")
    return {"file": "your Google Cloud client (google_client_secret.json)",
            "published": "the Tacitus desktop client, no Google Cloud project"}.get(source, "")


def check_auth(ea_dir: Path, env: dict | None = None):
    auth = ea_dir / "auth"
    if _closed(auth):
        return  # check_users_and_dirs has the row
    env = _read_env(ea_dir / ".env") if env is None else env
    # The Microsoft sign-in is needed while anything reads Graph: mail on
    # graph (or an unwired value, which reads graph), the calendar on
    # graph, or other people's free/busy on graph. A Gmail install with a
    # Google calendar and no Graph free/busy checks its Google sign-ins
    # instead (check_google_backends). With a record of the choice that
    # cannot be read neither is checked: check_backends has the row.
    b = _read_backends(ea_dir)
    check_google_backends(ea_dir, auth, b)
    if not _needs_graph(b):
        if b:
            ok("auth: graph sign-in",
               f"not needed (mail {b['mail']}, calendar {b['calendar']}, "
               f"availability {b['availability']})")
        else:
            info("auth: mail and calendar sign-ins",
                 "not checked: the file that says which ones are yours cannot be read "
                 "(the backend choice row)")
        gclient = google_client_path(auth)
        if gclient:
            ok("auth: google client", gclient)
        check_drive(ea_dir, auth)
        key = auth / "scheduled-send-hmac.key"
        (ok if key.exists() else warn)("auth: scheduled-send-hmac.key", "" if key.exists() else "missing",
                                       "docs/SETUP.md 'The deferred-send signing key'")
        return
    try:
        import graph_gate_client as _graph_gate
        gated = _graph_gate.on()
    except Exception:
        gated = False
    if gated:
        # The Graph gate holds the Microsoft sign-in (docs/security-model.md, The
        # Graph gate): no token file is the owner's to check.
        got = _graph_gate.info(fresh=True)
        fix = "sudo bash deploy/enable-graph-gate.sh --status"
        if not got.get("ok"):
            if sys.platform == "darwin":
                fix += "; its last words: sudo tail /var/log/ea-graph-gate.log"
            fail("auth: graph sign-in (the Graph gate)", "the gate does not answer", fix)
        elif not got.get("signed_in"):
            chat = "say connect Outlook in the chat, or " if isinstance(got.get("signin"), dict) else ""
            fail("auth: graph sign-in (the Graph gate)", "the gate has no Microsoft sign-in",
                 chat + "sudo bash deploy/enable-graph-gate.sh --sign-in")
        elif got.get("why"):
            fail("auth: graph sign-in (the Graph gate)",
                 f"the gate has a Microsoft sign-in and could not renew it: {got['why']}", fix)
        elif got.get("passkeys_unusable"):
            fail("auth: graph sign-in (the Graph gate)",
                 "the gate's passkey file cannot be used, so in enforce mode it sends nothing", fix)
        else:
            (ok if got.get("mode") == "enforce" else warn)(
                "auth: graph sign-in (the Graph gate)",
                f"{got.get('account') or 'signed in'}; {got.get('mode')} mode",
                "sudo bash deploy/enable-graph-gate.sh --enforce")
    p = auth / "msal_token_cache.json"
    sources = [] if p.exists() or gated else _graph_auth_sources()
    ok("auth: graph sign-in path", graph_sign_in_path(env, p, sources))
    if sources:
        # No MSAL cache: an owner plugin's auth source supplies the token
        # (docs/plugins.md). Ask it for one now.
        try:
            import plugin_registry
            good = any(True for _ in plugin_registry.owner_auth_tokens("graph"))
        except Exception:
            good = False
        (ok if good else fail)("auth: graph token source",
                               f"{', '.join(sources)}: "
                               f"{'a token now' if good else 'no valid token now'}",
                               "the plugin's README says how to refresh its token")
    elif p.exists():
        good, why = _json_ok(p)
        (ok if good else fail)("auth: msal_token_cache.json", why or "parses",
                               "docs/SETUP.md 'Microsoft Graph app registration'; a torn file: keep its first JSON object (graph_client does this on load)")
        if good:
            check_graph_scopes(p, env)
    elif not gated:
        fail("auth: msal_token_cache.json", "missing", "docs/SETUP.md 'Microsoft Graph app registration', then python3 preprocessor/graph_actions.py list-mail --folder inbox --top 1")
    gclient = google_client_path(auth)
    if gclient:
        ok("auth: google client", gclient)
    toks = sorted(auth.glob("google_token_*.json")) if auth.exists() else []
    (ok if toks else warn)("auth: google tokens", f"{len(toks)} account file(s)",
                           "docs/SETUP.md 'Google OAuth app': google_calendar_client.py --setup for each Google account in scheduling-preferences.json")
    check_drive(ea_dir, auth)
    key = auth / "scheduled-send-hmac.key"
    (ok if key.exists() else warn)("auth: scheduled-send-hmac.key", "" if key.exists() else "missing",
                                   "docs/SETUP.md 'The deferred-send signing key'")


def _read_backends(ea_dir: Path, owner: bool | None = None) -> dict:
    """mail, calendar (as accounts.configured reads them in this process,
    with their accounts) and availability; {} when the owner's record of
    the choice is there and cannot be read."""
    b = dict(_backends(ea_dir))
    try:
        import accounts
        cfg = ea_dir / "config" / "ea-config.json"
        owner = accounts.is_owner() if owner is None else owner
        if accounts.unreadable_line(owner=owner):
            return {}
        for kind in ("mail", "calendar"):
            value = accounts.configured(kind, owner=owner, config_path=cfg)
            b[kind] = value if accounts.is_wired(kind, value) else accounts.DEFAULT
            b[f"{kind}_account"] = accounts.account(kind, owner=owner, config_path=cfg)
    except Exception:
        b["mail"], b["calendar"] = "graph", "graph"
    return b


def _needs_graph(b: dict) -> bool:
    return "graph" in (b.get("mail"), b.get("calendar"), b.get("availability"))


def _google_token(auth: Path, account: str, suffix: str = "") -> Path:
    """gmail_client's (suffix "_gmail") or google_calendar_client's token
    file for one account."""
    safe = account.replace("@", "_at_").replace(".", "_")
    return auth / f"google_token_{safe}{suffix}.json"


def check_google_backends(ea_dir: Path, auth: Path, b: dict) -> None:
    """The Gmail sign-in when mail.backend is gmail, and the Google
    Calendar sign-in when calendar.backend is google: the account the
    choice names has its token file, and the file parses."""
    for kind, value, suffix, label, fix in (
            ("mail", "gmail", "_gmail", "auth: gmail sign-in",
             "python3 preprocessor/gmail_client.py --setup --email {a}"),
            ("calendar", "google", "", "auth: google calendar sign-in",
             "python3 preprocessor/google_calendar_client.py --setup")):
        if b.get(kind) != value:
            continue
        acct = b.get(f"{kind}_account") or ""
        if not acct:
            fail(label, f"{kind}.backend is {value} but no account is named",
                 f"python3 preprocessor/accounts.py set --mail {b.get('mail')} --mail-account <address>"
                 + (f" --calendar google --calendar-account <address>" if kind == "calendar" else ""))
            continue
        tok = _google_token(auth, acct, suffix)
        if kind == "mail" and _gmail_labels_chosen(ea_dir):
            fix += " --labels"
        if not tok.exists():
            fail(label, f"{acct}: not signed in", fix.format(a=acct))
            continue
        good, why = _json_ok(tok)
        (ok if good else fail)(label, f"{acct}: {why or 'signed in'}", fix.format(a=acct))
        if kind == "mail" and good:
            check_gmail_labels(ea_dir, tok, acct)
    if b.get("mail") == "gmail" and b.get("mail_account"):
        check_gmail_is_owner(ea_dir, b["mail_account"])


def check_gmail_is_owner(ea_dir: Path, acct: str) -> None:
    """The Gmail account mail comes from is one of the user's own
    addresses (institution.owner_addresses): else the closure scrubber, the
    tagger and calendar people read the user's own mail as a stranger's."""
    try:
        prof = json.loads((ea_dir / "config" / "user-profile.json").read_text())
    except (OSError, ValueError):
        return
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
    import institution
    if acct.strip().lower() in institution.owner_addresses(prof if isinstance(prof, dict) else {}):
        ok("auth: gmail account is yours", acct)
        return
    warn("auth: gmail account is yours",
         f"{acct} is in none of the address keys of user-profile.json, so your own mail from it "
         "reads as a stranger's",
         f"add it to gmail_accounts in {ea_dir}/config/user-profile.json, or run "
         "python3 scripts/install/user_init.py --phase auth again")


GMAIL_LABEL_SCOPE = "https://www.googleapis.com/auth/gmail.modify"


def _label_readers(ea_dir: Path) -> list[str]:
    """The readers this install turns on that change Gmail labels: the mail
    tagger, the admissions filter, and the list digests (each digest is
    archived after its post)."""
    try:
        cfg = json.loads((ea_dir / "config" / "ea-config.json").read_text())
    except (OSError, ValueError):
        cfg = {}
    cfg = cfg if isinstance(cfg, dict) else {}
    out = [name for key, name in (("mail_tagger", "the mail tagger"),
                                  ("admissions_filter", "the admissions filter"))
           if isinstance(cfg.get(key), dict) and cfg[key].get("enabled") is True]
    try:
        lists = json.loads((ea_dir / "config" / "list-digests.json").read_text()).get("lists")
    except (OSError, ValueError, AttributeError):
        lists = None
    if lists:
        out.append("the list digests")
    return out


def _gmail_labels_chosen(ea_dir: Path) -> bool:
    """Whether setup recorded a yes to label changes for the Gmail sign-in
    (ea-config.json mail.labels, user_init.write_gmail_choice). It only
    shapes the sign-in line printed here."""
    try:
        mail = json.loads((ea_dir / "config" / "ea-config.json").read_text()).get("mail")
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(mail, dict) and mail.get("labels") is True


def check_gmail_labels(ea_dir: Path, tok: Path, acct: str) -> None:
    """On a Gmail install, one informational line on label changes. The
    readers that change labels (the tagger, the admissions filter, the
    list digests) need the sign-in that allows them (gmail.modify,
    gmail_client.py setup --labels); without it their writes fail and say
    so, and reads still work. A sign-in without it is a choice (an install
    from before setup asked, or a no at setup), so the line never warns."""
    readers = _label_readers(ea_dir)
    try:
        scopes = json.loads(tok.read_text()).get("scopes") or []
    except (OSError, ValueError, AttributeError):
        scopes = []
    scopes = scopes.split() if isinstance(scopes, str) else scopes
    label = "auth: gmail label changes"
    if GMAIL_LABEL_SCOPE in scopes:
        ok(label, f"{acct}: allowed" + (f", for {', '.join(readers)}" if readers else ""))
        return
    ok(label, f"{acct}: not allowed by this sign-in"
       + (f", so {', '.join(readers)} read mail and change nothing" if readers else "")
       + f". To allow them: python3 preprocessor/gmail_client.py setup --email {acct} --labels")


def _drive_token(auth: Path, account: str) -> Path:
    """The Drive reader's token file for one account (drive_client._token_path)."""
    safe = account.replace("@", "_at_").replace(".", "_")
    return auth / f"google_token_{safe}_drive.json"


def check_drive(ea_dir: Path, auth: Path) -> None:
    """The Drive reader: each account user-profile.json lists has a token.
    Without one, a private Google Docs link in mail answers 401 and the EA
    asks for the text instead; that is a working install, so a miss warns."""
    try:
        prof = json.loads((ea_dir / "config" / "user-profile.json").read_text())
        listed = [str(a).strip().lower() for a in prof.get("drive_accounts") or []
                  if isinstance(a, str) and a.strip()]
    except (OSError, ValueError, AttributeError):
        listed = []
    signed = sorted(auth.glob("google_token_*_drive.json")) if auth.exists() else []
    if not listed:
        ok("auth: google drive", f"no accounts listed (optional; {len(signed)} signed in)")
        return
    missing = [a for a in listed if not _drive_token(auth, a).exists()]
    if missing:
        warn("auth: google drive", f"not signed in: {', '.join(missing)}",
             "docs/SETUP.md 'Google Drive': say 'connect Google Drive <account>' in the chat "
             "for each, or run python3 preprocessor/drive_client.py setup --email <account> in a "
             "terminal")
    else:
        ok("auth: google drive", f"{len(listed)} account(s) signed in, read only")


GRAPH_AUTH_METHODS = ("", "confidential", "device_code", "interactive")
OUTLOOK_WEB_PLUGIN = "https://github.com/arpg/tacitus-plugin-outlook-web-auth"
OUTLOOK_WEB_FIX = (f"install the owner plugin outlook-web-auth ({OUTLOOK_WEB_PLUGIN}, README "
                   "'Moving from the core's copy'), or move to an app registration "
                   "(docs/AUTHENTICATION.md, Option A or B)")


def _owner_crontab() -> str:
    try:
        r = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=20)
    except Exception:
        return ""
    return r.stdout if r.returncode == 0 else ""


def check_outlook_web_path(env: dict, *, cron_text: str | None = None,
                           sources: list[str] | None = None):
    """An install set up for the Outlook web token path the core carried
    before v0.1.0: GRAPH_AUTH_METHOD=playwright, or a crontab line that
    runs the removed token_refresh.py. Without an owner plugin that
    supplies a Graph token, Outlook access stops when the last harvested
    token expires. Silent on an install with neither sign."""
    method = (env.get("GRAPH_AUTH_METHOD") or "").strip().lower()
    cron_text = _owner_crontab() if cron_text is None else cron_text
    old_cron = any("token_refresh.py" in ln and not ln.lstrip().startswith("#")
                   for ln in cron_text.splitlines())
    if method not in GRAPH_AUTH_METHODS and method != "playwright":
        warn("auth: GRAPH_AUTH_METHOD", f"{method!r} is not read",
             "use confidential, device_code or interactive, or remove it (docs/AUTHENTICATION.md)")
    if method != "playwright" and not old_cron:
        return
    sources = _graph_auth_sources() if sources is None else sources
    if not sources:
        signs = (["GRAPH_AUTH_METHOD=playwright"] if method == "playwright" else []) + \
                (["a crontab line runs token_refresh.py"] if old_cron else [])
        fail("auth: outlook web token path",
             "; ".join(signs) + ": v0.1.0 moved this path to an owner plugin, and none supplies a Graph token",
             OUTLOOK_WEB_FIX)
    elif old_cron:
        fail("auth: outlook web token path",
             f"{', '.join(sources)} supplies the token, but a crontab line still runs the removed token_refresh.py",
             "replace that line with the one `ea-plugin.py cron-lines` prints")
    else:
        ok("auth: outlook web token path",
           f"{', '.join(sources)} supplies the token; GRAPH_AUTH_METHOD=playwright is no longer read")


def check_slack(env: dict):
    tok = env.get("SLACK_BOT_TOKEN", "")
    if not tok:
        return
    try:
        import urllib.request
        req = urllib.request.Request("https://slack.com/api/auth.test", method="POST", data=b"",
                                     headers={"Authorization": f"Bearer {tok}",
                                              "Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=15) as r:
            body = json.loads(r.read())
            scopes = set((r.headers.get("x-oauth-scopes") or "").split(","))
    except Exception as e:
        fail("slack: auth.test", str(e)[:120], "check the network and SLACK_BOT_TOKEN")
        return
    if not body.get("ok"):
        fail("slack: auth.test", body.get("error", "?"), "regenerate the bot token (docs/SETUP.md 'The Slack app')")
        return
    ok("slack: auth.test", f"team {body.get('team_id')} bot {body.get('user_id')}")
    missing = [s for s in REQUIRED_SLACK_SCOPES if s not in scopes]
    (ok if not missing else fail)("slack: bot scopes", "all present" if not missing else "missing " + ", ".join(missing),
                                  "api.slack.com/apps > OAuth & Permissions > Bot Token Scopes; then reinstall (docs/SETUP.md 'The Slack app')")
    cid = env.get("EA_SLACK_CHANNEL_ID", "")
    if cid:
        try:
            req = urllib.request.Request("https://slack.com/api/conversations.info", method="POST",
                                         data=f"channel={cid}".encode(),
                                         headers={"Authorization": f"Bearer {tok}"})
            with urllib.request.urlopen(req, timeout=15) as r:
                info = json.loads(r.read())
            ch = info.get("channel") or {}
            if not info.get("ok"):
                fail("slack: EA channel", info.get("error", "?"), "invite the bot to the channel; check EA_SLACK_CHANNEL_ID")
            elif not ch.get("is_private"):
                fail("slack: EA channel", f"#{ch.get('name')} is PUBLIC", "the EA channel must be private (docs/SETUP.md 'The private channel')")
            elif not ch.get("is_member"):
                fail("slack: EA channel", f"bot is not a member of #{ch.get('name')}", "/invite @EA in the channel")
            else:
                ok("slack: EA channel", f"#{ch.get('name')} private, bot is a member")
        except Exception as e:
            warn("slack: EA channel", str(e)[:100])


def check_frontend(ci: bool = False) -> None:
    """The chat frontend the bot runs: the web chat or Slack passes. Any
    other value FAILs (a WARN under --ci, which never fails on the
    install's state); the bot does not start on it."""
    if CHAT_FRONTEND in CHAT_FRONTENDS:
        ok("chat frontend", CHAT_FRONTEND)
        return
    (warn if ci else fail)(
        "chat frontend", f"{CHAT_FRONTEND!r} is not web or slack; the bot does not start on it",
        f'set "frontend" to web (the self-hosted web chat, docs/webchat.md) or slack in '
        f"{_private_dir() / 'chat.json'} and in the chat block of ~/.ea/config/ea-config.json, "
        f"then restart the bot")


def check_slack_packages() -> None:
    """Slack's two packages (requirements-slack.txt), which only an install
    whose chat runs on Slack gets: FAIL with the install command when this
    interpreter lacks one, as the bot cannot start without them."""
    name = "slack: packages"
    req = REPO / "requirements-slack.txt"
    if not req.is_file():
        return
    sys.path.insert(0, str(REPO / "scripts" / "install"))
    try:
        import install_plan
        gone = install_plan.missing([req])
    except Exception as e:
        warn(name, f"not checked: {e}")
        return
    if gone:
        fail(name, f"missing {', '.join(gone)}; the bot does not start on Slack without them",
             f"{sys.executable} -m pip install -r {req} (scripts/install/setup.sh does it on "
             "its next run on a Slack install)")
    else:
        ok(name, "installed")


def check_chat(env: dict):
    """The chat platform checks for the configured frontend, and the web
    chat's when it runs alone or as the shadow (both are reported)."""
    if CHAT_FRONTEND == "slack":
        if NEEDS_CHAT:
            check_slack_packages()
        check_slack(env)
    elif CHAT_FRONTEND == "memory":
        if not NEEDS_CHAT:
            return
        warn("chat: memory frontend", "checks skipped; the memory frontend is for tests",
             "set chat.frontend to web or slack in ~/.ea/config/ea-config.json")
    if NEEDS_CHAT and "web" in (CHAT_FRONTEND, CHAT_CFG.get("shadow")):
        check_web(CHAT_CFG.get("web") if isinstance(CHAT_CFG.get("web"), dict) else {})


# The HTTPS port docs/SETUP.md "Web chat" publishes the chat on, and the
# shortest pairing token the bot takes (botcore/botcore/chat/web_frontend.py).
WEB_SERVE_PORT = 8444
WEB_MIN_TOKEN = 16
# A container install (compose.yaml sets it): the web chat sits behind a
# TLS proxy on a host name of its own, not behind `tailscale serve`.
WEB_CONTAINER_SEED = ("docker compose run --rm owner python3 /opt/ea-system/deploy/docker/"
                      "chat_seed.py web --public-url https://<host>/chat")


def _in_container() -> bool:
    return os.environ.get("EA_CONTAINER") == "docker"


def _web_private_problem(path: Path, kind: str) -> str | None:
    """None when `path` is a `kind` ("dir" or "file") this user owns, not a
    symlink, with no permission for group or others; else what is wrong
    (the bot's own rule, web_frontend.private_problem). Metadata only."""
    try:
        st = os.lstat(path)
    except OSError as e:
        return f"{path}: {e.strerror or e}"
    if stat.S_ISLNK(st.st_mode):
        return f"{path} is a symlink"
    if not (stat.S_ISDIR(st.st_mode) if kind == "dir" else stat.S_ISREG(st.st_mode)):
        return f"{path} is not a {'directory' if kind == 'dir' else 'regular file'}"
    if st.st_uid != os.geteuid():
        return f"{path} is owned by uid {st.st_uid}, not by you"
    if st.st_mode & 0o077:
        return f"{path} has mode {oct(st.st_mode & 0o777)}; it must be {'0700' if kind == 'dir' else '0600'}"
    return None


def _mac_peer():
    """botcore/botcore/chat/mac_peer.py from this checkout, loaded by path
    (standard library only)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "_doctor_mac_peer", REPO / "botcore" / "botcore" / "chat" / "mac_peer.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _mac_tailscale_note() -> str:
    """On a Mac, the sign-in row's last words: which Tailscale runs, and
    whether the root step denies the assistant's account direct access to
    its local API (defence in depth; the `web chat: Tailscale sign-in` row
    says whether the login counts, which on a Mac needs a listed release,
    docs/macos-compat.md D)."""
    if sys.platform != "darwin":
        return ""
    try:
        mp = _mac_peer()
        daemons = mp.tailscale_daemons()
    except Exception as e:  # a note, never a failed row
        return f"; which Tailscale runs here could not be read ({e})"
    if not daemons:
        return "; no Tailscale runs on this Mac: start it, or pair each browser with a code"
    if mp.root_daemon_uid(daemons) != 0:
        return (f"; Tailscale here: {mp.variant(daemons)}, which does not run as root, so each "
                f"browser pairs once with a code")
    try:
        ts = _tailnet_source()
        try:
            resident = _owner_trust().resident_user()
        except Exception:
            resident = "ea-bot"
        denied = ts.resident_direct_access_denied_mac(resident)
    except Exception:
        denied = False
    direct = ("the assistant's direct access to its local API is denied" if denied else
              "the assistant's direct access to its local API is not denied: run "
              "sudo bash deploy/enable-resident-netpolicy.sh")
    return f"; Tailscale here: {mp.variant(daemons)}; {direct}"


def _tailnet_source():
    """botcore/botcore/chat/tailnet_source.py from this checkout, loaded by
    path (standard library only)."""
    import importlib.util
    name = "_doctor_tailnet_source"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, REPO / "botcore" / "botcore" / "chat" / "tailnet_source.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod                  # registered before it runs, as an import does
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return mod


WEB_UNIX_SOCKET = "webchat-serve.sock"


def web_unix_socket(wcfg: dict, store_dir: Path) -> str:
    """The chat's Unix socket for tailscale serve, as the bot places it:
    the web block's unix_socket, else beside the store; "" off Linux or
    when the block turns it off (web_frontend.UNIX_SOCKET_FILE)."""
    if not sys.platform.startswith("linux"):
        return ""
    sock = wcfg.get("unix_socket")
    return str(store_dir / WEB_UNIX_SOCKET) if sock is None else str(sock or "").strip()


WEB_GRACE_KEY = "tcp_header_grace_from"
WEB_GRACE_S = 7 * 86400


def web_tcp_grace_until(store: Path | None) -> float | None:
    """When this install's grace for the header over TCP ends, from the
    store's meta (web_frontend.TCP_GRACE_KEY), read through a read-only
    connection; None for none or no store, and on a Mac, where no grace
    applies (web_frontend.tcp_grace_until)."""
    if store is None or not store.exists() or sys.platform == "darwin":
        return None
    import sqlite3
    import urllib.parse
    try:
        conn = sqlite3.connect(f"file:{urllib.parse.quote(str(store))}?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute("SELECT value FROM meta WHERE key=?", (WEB_GRACE_KEY,)).fetchone()
        finally:
            conn.close()
        return float(row[0]) + WEB_GRACE_S if row else None
    except (sqlite3.Error, TypeError, ValueError):
        return None


def check_web_tailnet_header(wcfg: dict | None = None, store_dir: Path | None = None,
                             store: Path | None = None) -> bool:
    """The `web chat: Tailscale sign-in` row (docs/security-model.md, Web chat):
    PASS when tailscale serve reaches the chat on its Unix socket; WARN
    while header sign-in runs over loopback TCP, the weaker mode, or is off
    for this daemon (with the serve command and the root step as the fixes);
    INFO when this computer has no Tailscale command at a fixed place. The
    daemon and its serve routes are read as you, as the bot reads them.
    True when the daemon was read (the direct address can be asked)."""
    name = "web chat: Tailscale sign-in"
    wcfg = wcfg or {}
    try:
        ts = _tailnet_source()
        facts, why = ts.read_facts()
        sock = web_unix_socket(wcfg, store_dir) if store_dir is not None else ""
        line = ""
        if sock:
            import urllib.parse
            try:
                port = urllib.parse.urlsplit(str(wcfg.get("public_url") or "")).port
            except ValueError:
                port = None
            base = "/" + str(wcfg.get("base_path") if wcfg.get("base_path") is not None
                             else "/chat").strip().strip("/")
            line = (f"sudo tailscale serve --bg --https={port or WEB_SERVE_PORT} "
                    f"--set-path {base} unix:{sock}")
        tcp = wcfg.get("tailscale_header_tcp", "auto")
        tcp = ("on" if tcp else "off") if isinstance(tcp, bool) else str(tcp).strip().lower()
        tcp = {"true": "on", "yes": "on", "1": "on", "false": "off", "no": "off",
               "0": "off"}.get(tcp, tcp if tcp in ("auto", "on", "off") else "auto")
        try:
            resident = _owner_trust().resident_user()
        except Exception:
            resident = "ea-bot"
        level, detail, fix = ts.posture(facts, why, socket_path=sock, tcp_mode=tcp,
                                        blocked=ts.resident_blocked(resident), serve_line=line,
                                        grace_until=web_tcp_grace_until(store))
    except Exception as e:  # a row, never a crash
        warn(name, f"the Tailscale check did not run ({e})")
        return False
    {"ok": ok, "info": info}.get(level, warn)(name, detail, fix)
    return facts is not None


def _direct_api_answer(url: str, timeout: float = 5.0) -> tuple[int | None, str]:
    """(the HTTP status of `GET <url>/api/me` with no sign-in, "") or (None,
    why it was not read). The request goes to the chat's own address as a
    browser's does, through whatever serves it (tailscale serve), carries
    no cookie and no token, follows no redirect and changes nothing: the
    chat answers 401 to it when its API answers for that address."""
    import urllib.error
    import urllib.request

    class _Stay(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **kw):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Stay)
    req = urllib.request.Request(url.rstrip("/") + "/api/me",
                                 headers={"User-Agent": "tacitus-doctor"})
    try:
        with opener.open(req, timeout=timeout) as r:
            return int(r.status), ""
    except urllib.error.HTTPError as e:
        return int(e.code), ""
    except (OSError, ValueError) as e:
        return None, str(getattr(e, "reason", e))


def _runs_as_resident() -> bool:
    """True when this doctor runs as the assistant's account, or when that
    cannot be told (the row is then skipped, never made on a guess). The
    account is the configured name (owner_trust.resident_user) and the
    default name both: a configured name this computer does not know is
    "cannot be told"; a computer with no account of the default name has
    no such account to be."""
    try:
        import pwd
        ot = _owner_trust()
        uid = os.geteuid()
        if ot.resident_user() != ot.RESIDENT_USER \
                and pwd.getpwnam(ot.resident_user()).pw_uid == uid:
            return True
        try:
            return pwd.getpwnam(ot.RESIDENT_USER).pw_uid == uid
        except KeyError:
            return False
    except Exception:
        return True


def check_web_direct(wcfg: dict, answer=None) -> None:
    """The `web chat: direct address` row: public_url answers the chat's
    API, not only its page. One request with no sign-in, made as you and
    never as the assistant's account: 401 is the chat's API saying "not
    the owner", so the address works; 421 means the chat refuses the name
    the address arrives under, and every browser there falls back to the
    relay or fails. `answer` stands in for the request in tests."""
    name = "web chat: direct address"
    url = str((wcfg or {}).get("public_url") or "").strip().rstrip("/")
    if not url.startswith("https://") or _runs_as_resident():
        return
    status, why = (answer or _direct_api_answer)(url)
    if status is None:
        info(name, f"{url} was not asked from this computer ({why}); open it on a device of "
                   "your network to check")
    elif status in (200, 401):
        ok(name, f"{url} answers the chat's API")
    elif status == 421:
        fail(name, f"{url} serves the page, but the chat's API refuses that address (HTTP 421): "
                   "no browser can use it, and a paired phone falls back to the relay",
             f"the bot's log says why (grep 'web chat' {_bot_log_shown()}): a line about "
             "X-Forwarded-Host or the Tailscale daemon names the cause; with no such line, "
             "update Tacitus (docs/updates.md) and restart the bot (sudo systemctl restart "
             "ea-chat-bot); check that web.public_url is the address `tailscale serve status` "
             "shows, then run the doctor again")
    else:
        warn(name, f"{url}/api/me answered HTTP {status}, not the chat's API",
             "check that `tailscale serve status` sends that address to the chat (the "
             "`web chat: Tailscale sign-in` row has the command), then run the doctor again")


def check_web(wcfg: dict) -> None:
    """The web chat's block as the bot serves it (docs/webchat.md, Config
    and Identity and auth): the settings (from the owner-private chat.json,
    a port, a base path, and a public_url with the chat's own HTTPS port
    under that path), the sign-in (the Tailscale login, or a private
    pairing token) and the store (a directory that is yours alone, outside
    the resident's tree, and what it holds); then the nightly snapshot,
    the push subscriptions and the relay. Each row passes or warns with its
    fix. Nothing is written; the store is read through a read-only
    connection, and the relay row asks the running bot with the pairing
    token, read through the owner checks and never shown."""
    try:
        ot = _owner_trust()
    except Exception as e:
        warn("web chat: settings", f"preprocessor/owner_trust.py not importable: {e}")
        return
    chat_json = _private_dir() / ot.CHAT_FILE
    container = _in_container()
    restart = ("then docker compose restart bot (docs/docker.md 'Web chat')" if container
               else "then sudo systemctl restart ea-chat-bot (docs/SETUP.md 'Web chat')")
    roots = ot.resident_roots()

    # the settings
    trusted = _trusted_chat_block()
    if trusted is None or not ot.runs_web(trusted):
        warn("web chat: settings",
             f"the web block comes from ea-config.json; the bot serves the web chat only "
             f"from {chat_json}",
             WEB_CONTAINER_SEED if container else
             "python3 preprocessor/owner_trust.py seed --chat (as yourself, at a terminal)")
    else:
        why, fixes = [], []
        port = wcfg.get("port", 8470)
        if not (str(port).isdigit() and 0 < int(port) < 65536):
            why.append(f"port {port!r} is not a port number")
            fixes.append("set web.port to 8470")
        base = "/" + str(wcfg.get("base_path") if wcfg.get("base_path") is not None
                         else "/chat").strip().strip("/")
        base = "" if base == "/" else base
        if not re.fullmatch(r"(/[A-Za-z0-9._~-]+)*", base):
            why.append(f"base_path {wcfg.get('base_path')!r} is not a plain path")
            fixes.append("set web.base_path to /chat")
        url = str(wcfg.get("public_url") or "").strip().rstrip("/")
        bind = str(wcfg.get("bind") or "127.0.0.1")
        example = (f"https://<host>{base}" if container
                   else f"https://<host>.<tailnet>.ts.net:{WEB_SERVE_PORT}{base}")
        if container and bind in ("127.0.0.1", "::1", "localhost"):
            why.append(f"bind {bind} is the container's own loopback, which no proxy reaches")
            fixes.append("set web.bind to 0.0.0.0 (chat_seed.py web does)")
        if not url:
            why.append("no public_url")
            fixes.append(f"set web.public_url to {example}, the address your TLS proxy serves "
                         f"(WEBCHAT_PUBLIC_URL; {WEB_CONTAINER_SEED})" if container else
                         f"set web.public_url to {example}, the address `tailscale serve "
                         f"--https={WEB_SERVE_PORT}` gives")
        else:
            import urllib.parse
            try:
                parts = urllib.parse.urlsplit(url)
                url_port = parts.port
            except ValueError:
                parts, url_port = None, None
            if parts is None or parts.scheme != "https" or not parts.hostname:
                why.append(f"public_url {url} is not an https address")
                fixes.append(f"set web.public_url to {example}")
            elif url_port is None and not container:
                why.append(f"public_url {url} has no port; the chat needs an HTTPS port of "
                           f"its own (one app per origin)")
                fixes.append(f"add the `tailscale serve --https` port: {example}")
            elif parts.path.rstrip("/") != base:
                why.append(f"public_url's path {parts.path or '/'} is not the base_path "
                           f"{base or '/'}")
                fixes.append(f"end web.public_url with {base or '/'}")
        if why:
            warn("web chat: settings", "; ".join(why),
                 f"{'; '.join(fixes)} in {chat_json}, {restart}")
        else:
            ok("web chat: settings", f"{url} serves {bind}:{int(port)}{base} (from {chat_json})"
               + ("; serve nothing else on that host name and port" if container else ""))

    store = Path(str(wcfg.get("store_path") or "") or _private_dir() / "webchat.sqlite")
    store_dir = store.parent

    # the sign-in
    token = Path(str(wcfg.get("pair_token_file") or "") or store_dir / "webchat-pair.token")
    login = str(wcfg.get("tailscale_login") or "").strip()
    trust = wcfg.get("trust_tailscale_header", True)
    header_on = trust is not False and str(trust).strip().lower() not in ("false", "0", "no", "off", "")
    token_why = None
    inside = ot.inside_roots(token, roots)
    if inside is not None:
        token_why = f"the pairing token file {token} is inside {inside}, which the resident controls"
    elif os.path.lexists(token):
        token_why = _web_private_problem(token, "file")
        if token_why is None and os.lstat(token).st_size < WEB_MIN_TOKEN:
            token_why = f"the pairing token in {token} is shorter than {WEB_MIN_TOKEN} characters"
    if token_why:
        warn("web chat: sign-in", f"{token_why}; the bot does not serve the web chat with it",
             f"leave web.pair_token_file empty in {chat_json}, or replace the file with a token "
             f"of {WEB_MIN_TOKEN} or more characters, mode 600, yours; {restart}")
    elif login and header_on:
        ok("web chat: sign-in", f"Tailscale login {login}"
           + (f"; pairing token at {token}" if os.path.lexists(token) else "")
           + _mac_tailscale_note())
    elif os.path.lexists(token):
        ok("web chat: sign-in", f"pairing token at {token}")
    elif container:
        warn("web chat: sign-in", f"no pairing token at {token} yet",
             "start the bot (docker compose --profile assistant up -d): it writes the token "
             "there (docs/docker.md 'Web chat')")
    else:
        warn("web chat: sign-in",
             f"no way to sign in yet: no tailscale_login{'' if header_on else ' (header off)'} "
             f"and no pairing token at {token}",
             f"set web.tailscale_login in {chat_json} to your login (`tailscale whois` shows "
             f"it), or start the bot once: it writes the pairing token there; {restart}")
    if login and header_on and not container:
        if check_web_tailnet_header(wcfg, store_dir, store):
            check_web_direct(wcfg)

    # the store, and what it holds
    facts = _check_web_store(store, store_dir, ot.inside_roots(store, roots), chat_json, restart)
    if facts is not None:
        check_web_backup(store)
        check_web_push(facts)
    check_web_relay(wcfg, store_dir, token)


def _check_web_store(store: Path, store_dir: Path, inside: Path | None, chat_json: Path,
                     restart: str) -> dict | None:
    """The `web chat: store` row: a private store outside the resident's
    tree, and, once it exists, its size, its message count and the age of
    its newest message, read with a read-only connection. The store's facts
    (_web_store_facts) when it was read, else None."""
    if inside is not None:
        warn("web chat: store", f"{store} is inside {inside}, which the resident controls",
             f"leave web.store_path empty (the owner-private directory) in {chat_json}; "
             f"{restart}")
        return None
    if not os.path.lexists(store_dir):
        warn("web chat: store", f"{store_dir} does not exist",
             f"mkdir -m 700 {store_dir}, or leave web.store_path empty in {chat_json}")
        return None
    why = _web_private_problem(store_dir, "dir")
    if why is None and os.path.lexists(store):
        why = _web_private_problem(store, "file")
    if why:
        warn("web chat: store", f"{why}; the bot does not serve the web chat from it",
             f"chmod 700 {store_dir}; chmod 600 {store} (both must be yours; never chown "
             f"another user's file, move it aside)")
        return None
    if not os.path.lexists(store):
        ok("web chat: store", f"{store} (made on the bot start, in a directory only you can "
                              f"open)")
        return None
    try:
        facts = _web_store_facts(store)
    except Exception as e:
        warn("web chat: store", f"{store} did not open read-only: {e}",
             f"the bot's log says more (grep 'web chat' {_bot_log_shown()}); "
             "scripts/webchat-backup.sh --list shows the snapshots to put back")
        return None
    last = (f"the last {_age(facts['now'] - facts['last_at'])} ago" if facts["last_at"]
            else "none yet")
    ok("web chat: store", f"{store} ({_size(facts['size'])}, {facts['messages']} messages, "
                          f"{last}; mode 0600, in a directory only you can open)")
    return facts


# The web chat's nightly snapshot (scripts/webchat-backup.sh): older than
# this many days, the backup row warns.
WEB_BACKUP_STALE_DAYS = 2
WEB_BACKUP_CRON = ("30 3 * * *  /opt/ea-system/scripts/webchat-backup.sh >> "
                   "~/.ea-private/logs/webchat-backup.log 2>&1")
# The relay client not connected for longer than this warns; a reconnect
# within it is the long poll's ordinary churn.
WEB_RELAY_DOWN_S = 600
# A browser whose pushes failed this many times in a row (a delivery sets
# the count back to 0) warns.
WEB_PUSH_FAILING = 3


def _age(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 120:
        return f"{s} s"
    if s < 7200:
        return f"{s // 60} min"
    if s < 2 * 86400:
        return f"{s // 3600} h"
    return f"{s // 86400} days"


def _size(n: float) -> str:
    if n < 1024:
        return f"{int(n)} bytes"
    for unit in ("KB", "MB", "GB"):
        n /= 1024
        if n < 1024 or unit == "GB":
            break
    return f"{n:.1f} {unit}"


def _web_store_facts(store: Path) -> dict:
    """What the store holds, through a read-only connection (it never takes
    a write lock): its size, the message count, the newest message's time
    and the push subscriptions."""
    import sqlite3
    import time as _time
    import urllib.parse
    conn = sqlite3.connect(f"file:{urllib.parse.quote(str(store))}?mode=ro", uri=True, timeout=5)
    try:
        messages, last_at = conn.execute("SELECT COUNT(*), MAX(posted_at) FROM messages").fetchone()
        try:
            subs = conn.execute(
                "SELECT COUNT(*), MAX(last_ok), COALESCE(SUM(failures), 0), "
                "COALESCE(SUM(failures >= ?), 0) FROM push_subscriptions",
                (WEB_PUSH_FAILING,)).fetchone()
        except sqlite3.OperationalError:
            subs = (0, None, 0, 0)
    finally:
        conn.close()
    return {"now": _time.time(), "size": os.stat(store).st_size, "messages": int(messages),
            "last_at": float(last_at) if last_at is not None else None,
            "subscriptions": int(subs[0]), "push_last_ok": subs[1],
            "push_failures": int(subs[2]), "push_failing": int(subs[3])}


def check_web_backup(store: Path, now: float | None = None) -> None:
    """The `web chat: backup` row: the newest snapshot under
    <private dir>/backups/webchat (scripts/webchat-backup.sh), a directory
    only the owner can open, taken within WEB_BACKUP_STALE_DAYS."""
    import time as _time
    root = _private_dir() / "backups" / "webchat"
    fix = (f"add the nightly line to your crontab (docs/SETUP.md 'Cron schedule'): "
           f"{WEB_BACKUP_CRON}; /opt/ea-system/scripts/webchat-backup.sh takes one now")
    try:
        snaps = [d for d in root.iterdir() if (d / "MANIFEST.tsv").is_file()]
    except OSError:
        snaps = []
    if not snaps:
        warn("web chat: backup", f"no snapshot of {store} in {root} yet", fix)
        return
    why = _web_private_problem(root, "dir")
    if why:
        warn("web chat: backup", why, f"chmod 700 {root}")
        return
    newest = max(snaps, key=lambda d: (d / "MANIFEST.tsv").stat().st_mtime)
    age = (now if now is not None else _time.time()) - (newest / "MANIFEST.tsv").stat().st_mtime
    if age > WEB_BACKUP_STALE_DAYS * 86400:
        warn("web chat: backup", f"the newest snapshot, {newest.name}, is {_age(age)} old "
                                 f"(more than {WEB_BACKUP_STALE_DAYS} days)", fix)
    else:
        ok("web chat: backup", f"{newest.name}, {_age(age)} ago, in {root} "
                               f"({len(snaps)} snapshot(s))")


def check_web_push(facts: dict) -> None:
    """The `web chat: push` row: the browsers that get notifications, when
    one was last delivered, and the failures since each one's last
    delivery; a browser that failed WEB_PUSH_FAILING times in a row warns."""
    n = facts["subscriptions"]
    if not n:
        ok("web chat: push", "no browser has notifications on (the Notifications switch in "
                             "the app's menu)")
        return
    last = facts["push_last_ok"]
    detail = (f"{n} browser(s); the last push delivered "
              f"{_age(facts['now'] - float(last)) + ' ago' if last else 'never'}; "
              f"{facts['push_failures']} failure(s) since each one's last delivery")
    if facts["push_failing"]:
        warn("web chat: push", f"{detail}; {facts['push_failing']} browser(s) failed "
                               f"{WEB_PUSH_FAILING} or more in a row",
             "revoke that browser in the app's menu (Notifications), then turn Notifications "
             "on again in it; the bot's log names the push service (grep 'web push' "
             f"{_bot_log_shown()})")
    else:
        ok("web chat: push", detail)


def _relay_status(wcfg: dict, token_path: Path, timeout: float = 5.0) -> tuple[dict | None, str]:
    """(the bot's `GET /api/relay/status`, "") or (None, why not). It signs
    in with the pairing token, read through the owner checks, on the bot's
    loopback port; the request changes nothing."""
    import urllib.error
    import urllib.request
    ot = _owner_trust()
    try:
        token = ot.read_owner_file(token_path).decode("utf-8").strip()
    except FileNotFoundError:
        return None, f"no pairing token at {token_path} to sign in with"
    except Exception as e:
        return None, f"the pairing token is not readable: {e}"
    host = str(wcfg.get("bind") or "127.0.0.1")
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    port = int(wcfg.get("port") or 8470)
    base = "/" + str(wcfg.get("base_path") if wcfg.get("base_path") is not None
                     else "/chat").strip().strip("/")
    hostport = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    # In a container the bot is the compose service `bot`; the Host header
    # still names its loopback port, the one name it answers for there.
    target = f"bot:{port}" if _in_container() else hostport
    req = urllib.request.Request(f"http://{target}{base.rstrip('/')}/api/relay/status",
                                 headers={"Cookie": f"ea_web={token}", "Host": hostport})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            doc = json.loads(r.read(1 << 20))
    except urllib.error.HTTPError as e:
        return None, f"the bot answered HTTP {e.code} on {target}"
    except (OSError, ValueError) as e:
        return None, f"the bot does not answer on {target} ({e})"
    return (doc, "") if isinstance(doc, dict) else (None, "the bot's answer is not a JSON object")


def check_web_relay(wcfg: dict, store_dir: Path, token_path: Path,
                    now: float | None = None) -> None:
    """The `web chat: relay` row (docs/webchat-relay.md): whether a relay is
    configured, its key file (the owner's alone), and the bot's view of it:
    connected, the last exchange with the relay, the paired devices and
    the ones waiting for approval. It warns when the client has not been
    connected for WEB_RELAY_DOWN_S, and while a device waits."""
    import time as _time
    relay = wcfg.get("relay")
    if not isinstance(relay, dict) or relay.get("enabled") is False:
        ok("web chat: relay", "not configured: a phone off your network cannot reach the chat "
                              "(docs/webchat-relay.md)")
        return
    key = Path(str(relay.get("key_file") or "") or store_dir / "webchat-relay.json")
    if os.path.lexists(key):
        why = _web_private_problem(key, "file")
        if why:
            warn("web chat: relay", f"{why}; the bot leaves the relay off",
                 f"chmod 600 {key} (it must be yours, a regular file)")
            return
    elif relay.get("install_id"):
        warn("web chat: relay", f"no key file at {key}, and install_id is pinned: the bot "
                                f"leaves the relay off",
             "put the key file back (scripts/webchat-backup.sh --list shows the snapshots), or "
             "drop install_id from the relay block to make a new one")
        return
    status, err = _relay_status(wcfg, token_path)
    if status is None:
        warn("web chat: relay", f"{relay.get('url') or 'no url'}; key file {key}; the bot's "
                                f"state is not read: {err}",
             "start the bot (sudo systemctl start ea-chat-bot), then run the doctor again")
        return
    if not status.get("enabled"):
        warn("web chat: relay", f"{relay.get('url') or 'no url'}: the bot runs no relay client",
             f"its log says why: grep relay {_bot_log_shown()}")
        return
    now = now if now is not None else _time.time()
    last_ok = float(status.get("last_ok") or 0)
    since = _age(now - last_ok) + " ago" if last_ok else "never"
    devices, pending = int(status.get("devices") or 0), int(status.get("pending") or 0)
    detail = (f"{status.get('relay_url') or relay.get('url')}: "
              f"{'connected' if status.get('connected') else 'not connected'}, the last exchange "
              f"{since}; {devices} device(s), {pending} waiting for approval; key file mode 0600")
    if not status.get("connected") and (not last_ok or now - last_ok > WEB_RELAY_DOWN_S):
        warn("web chat: relay", detail + (f"; {status.get('last_error')}"
                                          if status.get("last_error") else ""),
             "check the relay's url and that it answers (curl -sI <url>); the bot's log says "
             f"why (grep relay {_bot_log_shown()})")
    elif pending:
        warn("web chat: relay", detail,
             "compare the pairing code with the one on the phone, then approve or remove it "
             "under Add a device (or scripts/webchat-relay.py show and approve)")
    else:
        ok("web chat: relay", detail)


def _launchd_jobs() -> tuple:
    import launchd_labels
    return ((launchd_labels.label("ea-chat-bot"), True),
            (launchd_labels.label("ea-mail-mediator"), False))
LAUNCHD_PLIST = "/Library/LaunchDaemons/{}.plist"


def check_launchd_services():
    """macOS: the LaunchDaemons deploy/macos/install-services.sh installs."""
    for label, required in _launchd_jobs():
        r = subprocess.run(["launchctl", "print", f"system/{label}"], capture_output=True, text=True)
        pid = re.search(r"^\s*pid = (\d+)", r.stdout, re.M)
        if r.returncode == 0 and pid:
            ok(f"service: {label}", f"pid {pid.group(1)}")
        elif required and NEEDS_CHAT:
            fail(f"service: {label}", "not running" if r.returncode == 0 else "not loaded",
                 "sudo bash deploy/macos/install-services.sh; logs: ~/.ea-private/logs/*.launchd.log")
        else:
            warn(f"service: {label}", "not running" if r.returncode == 0 else "not loaded",
                 "required only when mail mediation is on (deploy/enable-mail-mediation.sh)"
                 if "mediator" in label else "the chat bot; not used by this profile")


def check_launchd_tool_gateway():
    """macOS: the optional tool gateway (deploy/enable-tool-gateway.sh), on an
    install with a model of its own. It runs as the owner, so its service
    file is root's and names the deployed code. launchd shows a process
    between two failed starts too, so the gateway itself must answer."""
    import launchd_labels
    import owner_trust
    import plistlib
    has_model = (owner_trust.private_dir() / "remote-llm.json").exists()
    label = launchd_labels.label("ea-tool-gateway")
    path, name, fix = Path(LAUNCHD_PLIST.format(label)), f"service: {label}", "sudo bash deploy/enable-tool-gateway.sh"
    if not path.exists():
        if has_model:
            info(name, f"not installed; optional: chat turns on your own model need it ({fix})")
        return
    if not has_model:
        warn(name, "installed, but remote-llm.json is missing, so it has no model and cannot start",
             f"put the file back, or remove the service: {fix} --rollback")
        return
    st = path.stat()
    args = plistlib.loads(path.read_bytes()).get("ProgramArguments") or []
    if st.st_uid != 0 or st.st_mode & 0o022 or args[1:2] != ["/opt/ea-system/preprocessor/tool_gateway.py"]:
        warn(name, f"{path} is not root's alone, or does not run the code in /opt/ea-system", fix)
        return
    r = subprocess.run(["launchctl", "print", f"system/{label}"], capture_output=True, text=True)
    pid = re.search(r"^\s*pid = (\d+)", r.stdout, re.M)
    if r.returncode != 0 or not pid:
        warn(name, "not running" if r.returncode == 0 else "not loaded", fix)
        return
    import remote_llm
    import tool_gateway
    said, again = tool_gateway.status(), "bash deploy/enable-tool-gateway.sh --restart"
    if not said.get("up"):
        warn(name, f"pid {pid.group(1)}, but it does not answer; its log: ~/.ea-private/logs/{label}.launchd.log", again)
    elif said.get("model") != remote_llm.config().get("model"):
        warn(name, f"port {said.get('port')} answers, but not for the model that remote-llm.json names", again)
    else:
        ok(name, f"pid {pid.group(1)}, and it answers")


def _mediator_ping():
    import mediator_ping
    return mediator_ping.ping(timeout=10)


def check_launchd_hardening(ping=_mediator_ping):
    """macOS counterpart of check_hardening: each plist root-owned, its
    program under /opt/ea-system, and no env file it loads writable by ea-bot;
    the mail mediator in its sandbox, and answering one harmless request
    through its queue (mediator_ping; `ping` stands in for it in tests)."""
    import plistlib
    try:
        eabot = pwd.getpwnam("ea-bot")
    except KeyError:
        return
    fix = "sudo bash deploy/macos/install-services.sh"
    for label, _ in _launchd_jobs():
        path = Path(LAUNCHD_PLIST.format(label))
        if not path.exists():
            continue
        st = path.stat()
        if st.st_uid != 0 or st.st_mode & 0o022:
            warn(f"hardening: {label}", f"{path} is not root-owned and closed to writes", fix)
            continue
        args = plistlib.loads(path.read_bytes()).get("ProgramArguments") or []
        env_files = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--env"]
        program = args[args.index("--") + 2] if "--" in args and len(args) > args.index("--") + 2 else ""
        if not program.startswith("/opt/ea-system/") or str(_resident_home()) + "/" in " ".join(args):
            warn(f"hardening: {label}", f"runs {program or '?'}; expected /opt/ea-system, nothing in ea-bot space", fix)
            continue
        bad = []
        for f in env_files:
            try:
                fst = os.stat(f)
            except OSError:
                continue  # an absent env file is skipped by the launcher
            if fst.st_uid == eabot.pw_uid or fst.st_mode & 0o022:
                bad.append(f)
        if bad:
            warn(f"hardening: {label}", f"loads env files ea-bot could rewrite: {', '.join(bad)}", fix)
            continue
        if "mediator" not in label:
            ok(f"hardening: {label}", "root-owned plist, code in /opt/ea-system, owner-private env")
            continue
        sandbox = _launchd_sandbox(args)
        if not sandbox.startswith("/"):
            warn(f"hardening: {label}", sandbox, fix)
            continue
        if not _launchd_sandbox_current(sandbox):
            warn(f"hardening: {label}", f"its sandbox profile {sandbox} differs from the one this code "
                                        "writes (an older list), or could not be compared with it", fix)
            continue
        # The profile in place is not enough: the mediator in it must answer.
        answered, line = ping() if ping else (True, "")
        if answered:
            ok(f"hardening: {label}", "root-owned plist, code in /opt/ea-system, owner-private env, "
                                      f"in the sandbox {sandbox}" + (f"; {line}" if line else ""))
        else:
            warn(f"hardening: {label}", f"in the sandbox {sandbox}, but {line}",
                 "sudo bash deploy/macos/install-services.sh (it moves the mediator back out of the "
                 "sandbox when it does not answer); logs: ~/.ea-private/logs/*.launchd.log")


def _launchd_sandbox(args: list) -> str:
    """The mail mediator's sandbox profile from its launcher arguments
    (deploy/macos/mediator-sandbox.sh): its path when it is a regular file
    root owns and no one else may write, else what is wrong."""
    if "--sandbox" not in args[:-1]:
        return ("runs with no sandbox: a fault in the mediator, or in a tool it runs, can write "
                "wherever you can (deploy/macos/mediator-sandbox.sh confines it)")
    profile = args[args.index("--sandbox") + 1]
    try:
        st = os.lstat(profile)
    except OSError:
        return f"its sandbox profile {profile} is missing, so the mediator does not start"
    if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
        return f"its sandbox profile {profile} is not root's alone, so the mediator does not start"
    return profile


def _launchd_sandbox_current(profile: str) -> bool:
    """The installed profile names what the code names now
    (mediator_sandbox_current in deploy/macos/mediator-sandbox.sh): the
    root step writes it, so an update that adds a name changes nothing on
    a Mac until that step runs again."""
    try:
        home = pwd.getpwuid(os.getuid()).pw_dir
        r = subprocess.run(["/bin/bash", "-c", '. "$0" && mediator_sandbox_current "$1" "$2" "$3"',
                            str(REPO / "deploy" / "macos" / "mediator-sandbox.sh"), profile, home,
                            os.path.realpath(_resident_home())], capture_output=True, timeout=30)
    except (OSError, KeyError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


NETPOLICY_FIX = "sudo bash deploy/apply-host.sh (or sudo bash deploy/enable-resident-netpolicy.sh)"


def check_launchd_netpolicy(job=None, state=None):
    """macOS: the resident's network policy (pf rules, deploy/macos/
    resident-netpolicy.sh) is installed: its rules file and LaunchDaemon
    plist root's alone, the job loaded, and the loader's last run clean
    (it exits 1 when it loaded its fallback or found the policy not in
    effect), and what the loader found at its last run (NP.pf_state, a
    minute old at most). The boundary audit also probes the policy as
    ea-bot; this reads files and launchctl only. `job` and `state` stand in
    for (label, plist, launchctl print text or None) and the state in tests."""
    import launchd_labels
    import resident_netpolicy as NP
    try:
        pwd.getpwnam("ea-bot")
    except KeyError:
        return
    name = "network policy"
    if job is None:
        label = NP.PF_LABEL
        r = subprocess.run(["launchctl", "print", f"system/{label}"], capture_output=True, text=True)
        job = (label, launchd_labels.plist_path(label), r.stdout if r.returncode == 0 else None)
    label, plist, shown = job
    rules = Path(NP.PF_RULES_FILE)
    if not plist.exists() and not rules.exists():
        warn(name, "not installed: ea-bot can open connections to this Mac's own services and to "
             "your local network", NETPOLICY_FIX)
        return
    bad = []
    for p in (plist, rules):
        try:
            st = p.lstat()
        except OSError:
            bad.append(f"{p} is missing")
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
            bad.append(f"{p} is not root's alone")
    if shown is None:
        bad.append(f"{label} is not loaded, so nothing loads the rules")
    else:
        m = re.search(r"^\s*last exit code = (\d+)", shown, re.M)
        if m and m.group(1) != "0":
            bad.append(f"the loader's last run exited {m.group(1)}: the policy was not in effect, or "
                       "the fallback (every local range refused, no allowlist) is loaded; see "
                       "/var/log/ea-resident-netpolicy.log")
    # What the loader found at its last run, a minute ago at most: the policy
    # in effect, not only loaded.
    state = state if state is not None else NP.pf_state()
    if state.get("problem"):
        bad.append(state["problem"])
    if bad:
        warn(name, "; ".join(bad), NETPOLICY_FIX)
    else:
        refused = state.get("refused") or "0"
        ok(name, f"{label} keeps {rules} in effect (checked every minute; {refused} packet(s) of "
                 "ea-bot refused since the rules loaded)")


def check_services():
    if sys.platform == "darwin":
        check_launchd_services()
        check_launchd_tool_gateway()
        return
    if not shutil.which("systemctl"):
        warn("systemd", "not available", "docs/SETUP.md 'Services'")
        return
    user_unit = Path.home() / ".config/systemd/user/ea-chat-bot.service"
    if user_unit.exists():
        warn("service: ea-chat-bot user unit", f"{user_unit} exists; the bot is the system unit",
             "systemctl --user disable --now ea-chat-bot, remove the file, systemctl --user "
             "daemon-reload, then sudo bash deploy/harden-permissions.sh (docs/SETUP.md 'Services')")
    for unit, required in SERVICES:
        r = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True)
        state = r.stdout.strip()
        if state != "active" and unit in USER_UNIT_SERVICES:
            u = subprocess.run(["systemctl", "--user", "is-active", unit], capture_output=True, text=True)
            if u.stdout.strip() == "active":
                ok(f"service: {unit}", "user unit")
                continue
        if state == "active":
            ok(f"service: {unit}")
        elif required and NEEDS_CHAT:
            fail(f"service: {unit}", state or "unknown",
                 "sudo bash deploy/harden-permissions.sh writes and starts the system unit "
                 "(docs/SETUP.md 'Services')")
        elif required:
            warn(f"service: {unit}", state or "not installed", "the chat bot; not used by this profile")
        else:
            warn(f"service: {unit}", state or "not installed",
                 {"ea-dashboard": "optional web board; bash deploy/enable-dashboard.sh installs it as your user unit (docs/SETUP.md 'Project dashboard'); not needed for reports",
                  "ea-mail-mediator": "required only when mail mediation is on (docs/mail-mediation-spec.md)"}[unit])


def check_resident_trust(ea_dir: Path):
    """The resident must not pass owner_trust.is_owner_process(): if it
    did, the owner-only checks would run as ea-bot (ledger.py refuses a
    database sidecar the owner's processes created) and the owner's
    private paths would resolve into ea-bot's home. Asked of the resident
    itself through the sudo rule the mediator uses; skipped when that
    rule is absent or the deployed tree is not there."""
    try:
        eabot_home = _resident_home()
    except KeyError:
        return
    code = eabot_home / "ea-system" / "preprocessor" / "owner_trust.py"
    if not code.exists() or not shutil.which("sudo"):
        return
    probe = ("import sys; sys.path.insert(0, sys.argv[1]); import owner_trust as ot; "
             "print('owner' if ot.is_owner_process() else 'resident', ot.private_dir())")
    try:
        r = subprocess.run(["sudo", "-n", "-u", "ea-bot", "/usr/bin/python3", "-I", "-c", probe,
                            str(code.parent)],
                           capture_output=True, text=True, timeout=30, cwd="/")
    except (OSError, subprocess.TimeoutExpired):
        return
    if r.returncode != 0:
        return  # no sudo rule for ea-bot here, or no python: nothing to report
    answer = r.stdout.strip()
    if answer.startswith("resident"):
        ok("resident trust", "ea-bot is not an owner process")
    else:
        fail("resident trust", f"ea-bot passes the owner test ({answer})",
             "preprocessor/owner_trust.py is_owner_process(): a .ea-private in ea-bot's home "
             "must not make it the owner; redeploy the current tree")


def check_hardening():
    """The owner's services must not run code or load an environment file from
    the ea-bot user's tree (deploy/harden-permissions.sh). ea-bot can rewrite
    its own tree, so a service that trusts a path there is an escalation route.
    A WARN, not a FAIL: the EA runs without it, but a real install should have
    it (see docs/security-model.md, "Owner services off the ea-bot tree")."""
    if sys.platform == "darwin":
        check_launchd_hardening()
        check_launchd_netpolicy()
        return
    if not shutil.which("systemctl"):
        return
    import pwd
    try:
        eabot_home = str(_resident_home())
    except KeyError:
        return  # no ea-bot user: check_users_and_dirs already failed
    r = subprocess.run(["systemctl", "is-active", "ea-chat-bot"],
                       capture_output=True, text=True)
    if r.stdout.strip() not in ("active", "activating", "reloading"):
        return  # service not installed/running: check_services covers that
    def _show(prop):
        return subprocess.run(["systemctl", "show", "-p", prop, "--value", "ea-chat-bot"],
                              capture_output=True, text=True).stdout.strip()
    import re as _re
    import stat as _stat
    try:
        eabot_uid = pwd.getpwnam("ea-bot").pw_uid
    except KeyError:
        return

    def _ea_writable(path: str) -> bool:
        # An env file ea-bot can rewrite: owned by ea-bot, or group-writable
        # by a group ea-bot is in. Owner-owned files under ea-bot's home
        # (e.g. .env.secrets, <owner>:<owner> 600) are safe and do not count.
        try:
            st = os.stat(path)
        except OSError:
            return False
        if st.st_uid == eabot_uid:
            return True
        return bool(st.st_mode & _stat.S_IWGRP)  # conservative: any group write

    execstart = _show("ExecStart")
    # EnvironmentFiles value: "/a (ignore_errors=no) /b (ignore_errors=yes)"
    env_paths = _re.findall(r"(/\S+?) \(ignore_errors=", _show("EnvironmentFiles"))
    fix = "sudo bash deploy/harden-permissions.sh"
    if f"{eabot_home}/" in execstart:
        warn("hardening: service code path",
             "ea-chat-bot runs code from the ea-bot tree (ea-bot owns the parent)", fix)
    elif any(_ea_writable(p) for p in env_paths):
        warn("hardening: service env file",
             "ea-chat-bot loads an env file ea-bot can rewrite", fix)
    else:
        ok("hardening: services off the ea-bot tree")


def check_mediator_guard(check=None):
    """Linux: what owner processes outside the mail mediator's sandbox trust
    is read-only to the running mediator (preprocessor/mediator_guard.py):
    by path under its AppArmor profile, or by read-only mounts alone, which
    an owner process's rewrite of a file lifts (#925). Silent when no
    mediator runs. `check` stands in for mediator_guard.check in tests."""
    if check is None:
        try:
            import mediator_guard
        except Exception:
            return
        check = mediator_guard.check
    got = check()
    if got is None:
        return
    status, detail, fix = got
    (ok if status == "PASS" else warn)("hardening: mediator guard", detail, fix)


def check_decks(ea_dir: Path):
    """The optional deck lane (the owner's slidev-decks plugin). WARN when it is not
    installed; FAIL only on a half install, which is what would surface to
    the user as a build that dies mid-way."""
    ref = Path("/srv/ea/presentations")
    try:
        bot_home = _resident_home()
    except KeyError:
        return
    node = bot_home / ".local" / "node" / "bin" / "node"
    template = bot_home / "presentations" / "decks" / "_template" / "node_modules"
    fix = "sudo bash deploy/enable-deck-builder.sh"
    mounted = (ref / "shared" / "scripts" / "build-deck.sh").exists()
    if not mounted and not node.exists():
        warn("deck builder", "not installed (optional)", fix)
        return
    (ok if mounted else fail)("deck builder: owner's presentations mounted read-only", str(ref), fix)
    (ok if node.exists() else fail)("deck builder: node for ea-bot", str(node), fix)
    (ok if template.is_dir() else warn)("deck builder: toolchain template",
                                        "" if template.is_dir() else "missing", fix)
    if mounted:
        try:
            opts = subprocess.run(["findmnt", "-no", "OPTIONS", str(ref)],
                                  capture_output=True, text=True).stdout
            (ok if "ro" in opts.split(",") else fail)("deck builder: mount is read-only", opts.strip(), fix)
        except OSError:
            pass
    for name in ("tailscale", "curl"):
        shim = REPO / "scripts" / "deck-bin" / name
        (ok if os.access(shim, os.X_OK) else fail)(f"deck builder: {name} shim executable", str(shim),
                                                   f"chmod 755 {shim}")


def check_plugins(ea_dir: Path):
    """Plugins refused a grant they have no right to (docs/plugins.md). One
    WARN for each v1 plugin that is switched on and that the owner never
    adopted under the lock: nothing checks its files, so it is off (no chat
    trigger, no tool grant, no scheduled run) until he adopts it. One WARN
    for each plugin whose run asked the ledger for more than its accepted
    manifest grants (plugin_registry.refusals), until a run of it passes
    clean. Each row carries the command that puts it right. Only the owner
    can read the lock, so another user's run says nothing here."""
    sys.path.insert(0, str(REPO / "preprocessor"))
    try:
        import plugin_registry
    except Exception as e:
        warn("plugins", f"the plugin registry does not load: {str(e)[:120]}")
        return
    if not plugin_registry._is_owner():
        return
    rows = [r for r in plugin_registry.unadopted_v1_plugins(ea_dir / "plugins") if r["enabled"]]
    if not rows:
        ok("plugins: none left unadopted")
    for r in rows:
        uses = " and ".join(w for w, on in (("a chat trigger", r["chat"]), ("a schedule", r["schedule"]))
                            if on) or "nothing yet"
        # The folder's name is the resident's to choose: the row carries it
        # only as the registry gives it (a name a command can take, quoted).
        cmd = plugin_registry.adopt_command(r["dir"])
        warn(f"plugin {r['name']}: not adopted",
             f"an old-style plugin with {uses}; nothing checks its files, so it is off until you adopt it",
             f"as the owner: {cmd} ({plugin_registry.ACCEPT_HINT})" if cmd else
             f"its folder name is not a plugin name: rename or remove it under {ea_dir / 'plugins'}")
    for name, kinds in sorted(plugin_registry.refusals().items()):
        if "ledger" in kinds:
            warn(f"plugin {name}: ledger access refused",
                 f"its run on {kinds['ledger'][:10]} asked the ledger for more than its accepted manifest "
                 "grants, so the call was refused and the run may have stopped or missed rows",
                 f"declare context.ledger_read / context.ledger_write in its plugin.json, then as the "
                 f"owner: {plugin_registry.adopt_command(name)} ({plugin_registry.ACCEPT_HINT}; "
                 f"a plugin installed from git: ea-plugin.py update {name})")


SECRETS_OFF_ARGV_MARK = ".secrets-off-argv"
_LOG_DAY = re.compile(r"(\d{4}-\d{2}-\d{2})\.log")


# The groups that can read the system's log: administrators (`sudo`, `wheel`,
# `admin`), and the log's own groups on Debian and with a systemd journal.
LOG_READER_GROUPS = ("sudo", "wheel", "admin", "adm", "systemd-journal")


def _others_read_system_log() -> bool:
    """True when a user besides root and the one who runs the doctor can
    sign in and is in a group that reads the system's log, by the group's
    list or as the user's own group. A service account with no login shell
    (the log daemon's) does not count. True also when the users cannot be
    listed."""
    import grp
    import pwd
    try:
        groups = [g for g in grp.getgrall() if g.gr_name in LOG_READER_GROUPS]
        named = {m for g in groups for m in g.gr_mem}
        users = pwd.getpwall()
    except (OSError, KeyError):
        return True
    gids = {g.gr_gid for g in groups}
    if not users or named - {u.pw_name for u in users}:
        return True
    return any(u.pw_uid not in (0, os.getuid()) and (u.pw_name in named or u.pw_gid in gids)
               and Path(u.pw_shell or "/bin/sh").name not in ("nologin", "false") for u in users)


def check_plugin_secret_rotation(ea_dir: Path, private: Path | None = None) -> None:
    """Scheduled plugin runs before the runner kept a plugin's secrets off
    the command line (#848) passed each value as an argument of sudo, and
    sudo writes its command lines to the system's log (the auth log or the
    journal), which an administrator group can read. One WARN per plugin
    that still has the same `.env.secrets` as on such a run: it ran then
    (an owner-private run log dated before its first run on the new runner,
    run-plugin.sh's mark), and the file is older than its last such run.
    The line goes once the secrets are rotated. No line where nobody but
    the owner can sign in and read that log. Reads names and times only:
    never the file, never a system log."""
    import time as _time
    if not _others_read_system_log():
        return
    plugins = ea_dir / "plugins"
    # The owner-private run logs run-plugin.sh writes (never the shared folder).
    logs = (private or _private_dir()).joinpath("logs", "plugins")
    try:
        dirs = sorted(p for p in plugins.iterdir() if p.is_dir() and not p.is_symlink())
    except OSError:
        return
    for d in dirs:
        try:
            st = os.lstat(d / ".env.secrets")
            if not stat.S_ISREG(st.st_mode):
                continue
            days = sorted(m.group(1) for m in map(_LOG_DAY.fullmatch, os.listdir(logs / d.name)) if m)
        except OSError:
            continue
        try:
            switched = os.stat(logs / d.name / SECRETS_OFF_ARGV_MARK).st_mtime
        except OSError:
            switched = None
        cutoff = _time.strftime("%Y-%m-%d", _time.localtime(switched)) if switched is not None else None
        before = [day for day in days if cutoff is None or day < cutoff]
        if not before:
            continue
        try:
            last = os.stat(logs / d.name / f"{before[-1]}.log").st_mtime
        except OSError:
            continue
        if st.st_mtime > last:
            continue
        warn(f"plugin {d.name}: rotate its secrets",
             f"its scheduled runs until {before[-1]} passed its secrets on sudo's command line, which "
             f"the system's sudo log keeps where administrators can read it",
             f"make new values at each service it signs in to and put them in {d / '.env.secrets'}; "
             f"this line goes once that file is newer than {before[-1]}")


def check_remote_llm():
    """The optional remote-LLM layer (docs/llm-lanes.md): the email writer
    and, beyond it, the mail gate, digests, briefings and scheduling agent
    on an OpenAI-compatible endpoint. Off is the normal state; on, it says
    which switches are in force and FAILs when one is on with no key."""
    sys.path.insert(0, str(REPO / "preprocessor"))
    try:
        import remote_llm
    except Exception as e:
        warn("remote LLM (optional)", f"module unreadable: {e}")
        return
    cfg = remote_llm.config()
    live = {k: v["effective"] for k, v in remote_llm.switches(cfg).items()
            if v["effective"] != "off"}
    if not live:
        ok("remote LLM (optional)", "off")
        return
    key = bool(remote_llm.api_key())
    detail = ", ".join(f"{k} {v}" for k, v in live.items())
    if cfg.get("shadow_until") and any(v == "shadow" for v in live.values()):
        detail += f"; shadow until {cfg['shadow_until']}"
    detail = f"{detail} ({cfg['model']} at {cfg['endpoint']})"
    (ok if key else fail)("remote LLM (optional)", detail,
                          f"add {remote_llm.SECRET_NAME} to the private secrets.env")


def check_privacy_rules():
    """The keep rules in force (preprocessor/privacy_rules.py), in one
    row: how much of the keep list's mail, applicant mail and the mail of
    the user's own rules a hosted model may see. WARN when remote-llm.json
    still names the keep list keep_from_anthropic or has a keep_ key no
    code reads, when a keep list has no local model to go with, when an
    endpoint is named that cannot be used with the mail gate off (the keep
    list then holds, privacy_rules.repairs, when it names anyone), and when
    the rules, an entry of them, the keep list or the mail gate's settings
    cannot be read, with the step that repairs it (privacy_rules.repairs)."""
    sys.path.insert(0, str(REPO / "preprocessor"))
    try:
        import remote_llm
        import model_routing
        import privacy_rules
        cfg = remote_llm.config()
        if not model_routing.keeps_mail(cfg):
            own = privacy_rules.stated_holds()
            detail = ("no local model set up: mail that a rule of yours keeps stays private, and every lane reads "
                      "the rest as it is" if own else "no local model set up: every lane reads mail as it is")
            fixes = privacy_rules.repairs(cfg) if own else []
            if cfg.get("endpoint_unused"):
                fixes.append("remote-llm.json names a model of your own that cannot be used: correct its endpoint "
                             "(https) and model (docs/remote-llm.md), or take them out")
            if cfg.get("keep_unused"):
                fixes.append("your keep list keeps nothing back: set up a model of your own "
                             "(docs/remote-llm.md), or take the list out")
            if fixes:
                warn("privacy rules", detail, "; ".join(fixes))
            else:
                ok("privacy rules", detail)
            return
        status, detail, fix = privacy_rules.doctor_row(cfg)
    except Exception as e:
        warn("privacy rules", f"unreadable: {e}")
        return
    {"PASS": ok, "WARN": warn}[status]("privacy rules", detail, fix)


def check_pdf_reader():
    """The level the owner's processes read a sender's PDF at
    (preprocessor/pdf_child.py, docs/security-model.md "Mail attachments"):
    PASS in the sandbox; WARN in the separated fallback, with what holds
    there, and WARN when no PDF is read. An error in the choice reads as
    not read, as it does for the reads."""
    sys.path.insert(0, str(REPO / "preprocessor"))
    name = "PDF reader"
    try:
        import pdf_child
        c = pdf_child.choose(refresh=True)
        how = pdf_child._fallback().probe() if c["level"] == pdf_child.SEPARATED else ""
        line = pdf_child.describe(c, how)
    except Exception as e:
        warn(name, f"not read: the level could not be chosen ({type(e).__name__})",
             "python3 preprocessor/pdf_child.py --check")
        return
    if c["level"] == pdf_child.SANDBOXED:
        ok(name, line)
    elif c["level"] == pdf_child.SEPARATED:
        warn(name, line + ". A parser exploit there could read what that account can read",
             "a Linux kernel with Landlock (5.13 or later, landlock in the lsm list) and seccomp, or "
             "sandbox-exec on macOS (docs/security-model.md, Mail attachments)")
    else:
        warn(name, line, "install poppler-utils (pdftotext), or run on a Linux kernel with Landlock "
                         "and seccomp (docs/security-model.md, Mail attachments)")


def check_chat_reads():
    """Which rule decides how far a chat turn reads mail kept from hosted
    models (item_context.reads, the owner's `chat_reads` in the private
    remote-llm.json), in plain words. PASS either way: both are the
    owner's choice."""
    sys.path.insert(0, str(REPO / "preprocessor"))
    name = "chat reads of kept mail"
    try:
        import remote_llm
        cfg = remote_llm.config()
        import privacy_rules
        gate = remote_llm.enforcing("mail", cfg)
        own = not gate and privacy_rules.stated_holds()
        full = cfg.get("chat_reads") == "full"
        handoff = cfg.get("handoff_reads") == "full"
    except Exception as e:
        warn(name, f"unreadable: {e}")
        return
    named = "in full" if full else "as its summary when it is kept on your machine"
    claude = (" A file for the Claude app may hold any of your mail, kept mail too." if handoff else
              " A file for the Claude app holds kept mail only as its keep level allows, and says what it left "
              f"out; an item you name and ask to include when you type the ask goes in {named}.")
    if not gate:
        ok(name, "the mail gate is off: every lane reads mail as it is" if not own else
           "the mail gate is off: mail that a rule of yours keeps stays private, and every lane reads the rest as it "
           "is" + ("; a chat message you type lets that turn read all of it" if full else ""))
    elif full:
        ok(name, "a chat message you type lets that turn read any of your mail in full, kept mail too; "
                 "scheduled runs, plugins and button taps get what each keep level allows." + claude)
    else:
        ok(name, "a chat message you type lets that turn read kept mail as its keep level allows (a "
                 "summary for mail kept on your machine); scheduled runs, plugins and button taps get "
                 "one fixed line for it." + claude)


def check_model_routing():
    """The owner's routing table (preprocessor/model_routing.py): the model
    each task runs on now, and the local model's state from its breaker
    and last call (no call of its own). WARN when a task set to local has
    no local model to run on or the local model does not answer; FAIL when
    routing.json fails the owner checks, since every task then reads auto."""
    sys.path.insert(0, str(REPO / "preprocessor"))
    try:
        import model_routing
        status, detail, fix = model_routing.doctor_row()
    except Exception as e:
        warn("model routing", f"unreadable: {e}")
        return
    {"PASS": ok, "WARN": warn, "FAIL": fail}[status]("model routing", detail, fix)


def check_push():
    """The optional phone push for installs with no chat platform
    (preprocessor/push_notify.py). Silent when no push.json exists; a
    push.json that fails the owner checks or names a bad URL FAILs. It
    sends nothing: `push_notify.py test` does."""
    sys.path.insert(0, str(REPO / "preprocessor"))
    try:
        import push_notify
    except Exception as e:
        warn("phone push (optional)", f"module unreadable: {e}")
        return
    try:
        settings = push_notify.load_settings()
    except Exception as e:
        fail("phone push (optional)", f"{push_notify.settings_path()} refused: {e}",
             "chmod 600 the file; it must be the owner's, in the private dir")
        return
    if settings is None:
        return
    bad = push_notify.problems(settings)
    if bad:
        fail("phone push (optional)", "; ".join(bad), f"fix {push_notify.settings_path()}")
        return
    extra = push_notify.warnings(settings)
    (warn if extra else ok)("phone push (optional)",
                            "; ".join(extra) or f"topic set at {settings.get('ntfy_url')}",
                            "python3 preprocessor/push_notify.py test sends one push")


# The persistence digest runs daily at 06:40; a day and a half without a
# completed run means its cron line is gone or each run fails.
DIGEST_STALE_HOURS = 36
DIGEST_SCRIPT = "/opt/ea-system/scripts/persistence-digest.py"


def check_persistence_digest(now: float | None = None):
    """The last completed run of scripts/persistence-digest.py, from the
    `checked` time in its owner-private snapshot. No snapshot WARNs (a new
    install before its first run); a run older than DIGEST_STALE_HOURS
    FAILs, because a change to ea-bot's own stores then goes unreported."""
    import time as _time
    from datetime import datetime
    import persistence_digest
    ot = _owner_trust()
    path = _private_dir() / persistence_digest.SNAPSHOT_FILE
    name = "persistence digest"
    fix = (f"the cron line is in docs/SETUP.md 'Cron schedule'; python3 {DIGEST_SCRIPT} runs it "
           "now, and ~/.ea-private/logs/persistence-digest.log says why a run failed")
    try:
        doc = json.loads(ot.read_owner_file(path))
    except FileNotFoundError:
        warn(name, f"no run yet ({path} missing)", fix)
        return
    except (OSError, ValueError, ot.OwnerTrustError) as e:
        fail(name, f"snapshot unreadable: {e}", fix)
        return
    try:
        checked = datetime.fromisoformat(str(doc.get("checked"))).timestamp()
    except (AttributeError, TypeError, ValueError):
        fail(name, "the snapshot has no run time", fix)
        return
    hours = ((now if now is not None else _time.time()) - checked) / 3600
    if hours > DIGEST_STALE_HOURS:
        fail(name, f"last completed run {hours:.0f} h ago (more than {DIGEST_STALE_HOURS} h)", fix)
    else:
        ok(name, f"last completed run {hours:.0f} h ago")


def check_logs(ea_dir: Path) -> None:
    """The records in the log folders, the Graph gate's included
    (preprocessor/log_rotate.py):
    a log that a measurement, a backtest or an audit reads whole is never
    rotated, so its bound is this row. WARN past RECORD_NOTE_BYTES, naming
    each; the size is all it reads (the shared folder is ea-bot's)."""
    import log_rotate
    big = log_rotate.records_over({"owner": _private_dir() / "logs", "shared": ea_dir / "logs",
                                   "gate": log_rotate.GATE_DIR})
    limit = log_rotate.RECORD_NOTE_BYTES // (1024 * 1024)
    if not big:
        ok("logs: records", f"every record under {limit} MB")
        return
    where = {"owner": "~/.ea-private/logs", "shared": "~/.ea/logs", "gate": str(log_rotate.GATE_DIR)}
    warn("logs: records",
         "; ".join(f"{where[r['folder']]}/{r['name']} {r['bytes'] / 1e6:,.0f} MB" for r in big),
         "nothing rotates a record, since its readers read it whole (docs/SETUP.md, \"Logs\"); "
         "move the old part aside by hand and check its readers, or keep it")


# Prints the name and version of each of its arguments that the interpreter
# holds as a package.
_HELD_PROBE = """
import sys
from importlib import metadata
for name in sys.argv[1:]:
    try:
        print(name, metadata.version(name))
    except Exception:
        continue
"""
_HELD_LINE = re.compile(r"([\w.-]{1,100}) (\d{1,9}(?:\.\d{1,9}){0,5})")
# Where a tool call finds python3 when ea-bot has no venv: the services'
# PATH less the owner's venv, which ea-bot cannot enter. On a Mac the
# installed service's own PATH is read first (resident_python.service_path).
_SYSTEM_PATH = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"
_HELD_WAIT_S = 30
_HELD_MAX_BYTES = 65536


def _read_answer(p: subprocess.Popen, wait_s: float, limit: int) -> bytes | None:
    """What the child `p` prints, when it ends with exit code 0 within
    `wait_s` and prints at most `limit` bytes; else None. The pipe is then
    closed and the child left as it is: it runs as another account, so the
    owner cannot kill it and never waits for it."""
    import select
    import time
    end = time.monotonic() + wait_s
    out = b""
    try:
        while len(out) <= limit:
            left = end - time.monotonic()
            if left <= 0 or not select.select([p.stdout], [], [], left)[0]:
                return None
            part = os.read(p.stdout.fileno(), 8192)
            if not part:
                return out if p.wait(timeout=max(end - time.monotonic(), 0.1)) == 0 else None
            out += part
        return None
    finally:
        p.stdout.close()


def _lacking(requirements, version) -> list[str]:
    """The packages of `requirements` (install_plan.requirement_lines' rows)
    that `version` does not know, or knows below their floor, in words."""
    import install_plan
    return [(f"{n}>={floor}" if floor else n) + (f" (installed {have})" if have else "")
            for n, floor, have in install_plan.unmet(requirements, version)]


def _check_resident_system_python(home: Path, req: Path) -> None:
    """The `ea-bot: packages` row of an install where ea-bot has no venv:
    its tool calls run the system python3, so that interpreter, started as
    ea-bot with its own user site, is asked which packages of `req` it
    holds and in which version. A line marked `# optional` never counts; a
    package below its `>=` floor counts as lacking. The answer is ea-bot's
    word: only names that were asked about, and the leading numbers of a
    version, are taken from it, for this row alone. WARN names the packages
    it lacks. No row when sudo refuses or the interpreter does not run,
    does not answer in time or answers at length (_read_answer).

    The setup on a Mac makes no venv, and its scheduled runs take the
    python3 of cron's block (check_cron_python), so there the row is about
    the chat's tool calls, and an install with no chat has none. It asks
    the PATH the installed chat service has. When another Python holds the
    packages, the fix is the root step, which writes that service again with
    its folder first. Else it is a pip command, only for a python3 the
    packages install on; for another (Apple's 3.9, one newer than 3.14) it
    is the step that makes the venv, which the chat's tool calls then use."""
    mac = sys.platform == "darwin"
    if mac and not NEEDS_CHAT:
        return
    try:
        import resident_python
        sys.path.insert(0, str(REPO / "scripts" / "install"))
        import install_plan
        from importlib.metadata import PackageNotFoundError
        path = (":".join(resident_python.service_path()) if mac else "") or _SYSTEM_PATH
        wanted = [r for r in install_plan.requirement_lines(req.read_text()) if not r[2]]
        # Without -I, which would hide ea-bot's user site. ea-bot can write
        # that site, so the answer has a limit in time and in size.
        p = subprocess.Popen(["sudo", "-n", "-u", "ea-bot", "env", f"HOME={home}", f"PATH={path}",
                              "python3", "-c", _HELD_PROBE, *(n for n, _, _ in wanted)],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             cwd="/")
        out = _read_answer(p, _HELD_WAIT_S, _HELD_MAX_BYTES)
    except (ImportError, OSError, ValueError, subprocess.TimeoutExpired):
        return
    if out is None:
        return
    said = dict(m.groups() for ln in out.decode("utf-8", "replace").splitlines()
                if (m := _HELD_LINE.match(ln)))

    def version(name):
        if name not in said:
            raise PackageNotFoundError(name)
        return said[name]
    lacks = _lacking(wanted, version)
    where = ("it has no Python environment of its own, so its tool calls "
             + ("in the chat run the python3 on the chat service's PATH" if mac else "run the system python3"))
    if not lacks:
        ok("ea-bot: packages", f"{where}, which holds every package in requirements.txt")
        return
    fix = 'docs/SETUP.md, "Python packages in three places": step 2 makes its environment'
    if mac:
        py = shutil.which("python3", path=path)
        ver = _python_version(py) if py else None
        filled = resident_python.bin_dir()
        if filled and filled != path.split(":")[0]:
            fix = ("sudo bash deploy/apply-host.sh (it writes the chat service again, with the Python that holds "
                   f"the packages first: {filled}/python3)")
        elif ver and (3, 10) <= ver <= (3, 14):
            fix = f'run: {py} -m pip install --break-system-packages -r {req} (docs/SETUP.md, "macOS notes")'
        else:
            shown = f"{py} is Python {ver[0]}.{ver[1]}" if ver else "the version of that python3 is not known"
            fix += f" ({shown}, and the packages need 3.10 to 3.14)"
    warn("ea-bot: packages", f"{where}, which lacks {', '.join(lacks)}", fix)


def _broken_environment(venv: Path) -> str:
    """Why the environment at `venv` counts as none for the lanes
    (claude_cli.resident_venv_missing), from its folders alone, or ""."""
    try:
        os.stat(venv)
    except FileNotFoundError:
        return "it is a link to a folder that is not there"
    except OSError:
        return "your account cannot read that folder"
    if not os.access(venv, os.R_OK | os.X_OK):
        return "your account cannot read that folder"
    try:
        os.stat(venv / "bin" / "python3")
    except PermissionError:
        return "your account cannot reach its bin/python3"
    except OSError:
        return "its bin/python3 is gone, or links to a Python that is not there"
    if not any(venv.glob("lib/python*/site-packages")):
        return "it has no site-packages folder that can be read"
    return ""


def check_resident_packages(ea_dir: Path | None = None) -> None:
    """ea-bot's own venv against requirements.txt (the assistant's lanes run
    on it when it holds every line). Reads the names of the venv's
    dist-info folders and nothing else, as the lanes do; never runs that
    interpreter or pip. WARN names the missing packages and the fix that
    can work for the layout found (claude_cli.resident_fix). With no venv
    the row is about the system python3 its tool calls then run
    (_check_resident_system_python). A venv that is there and does not work
    is a WARN with what is wrong (_broken_environment). No row when there
    is no account, or when the folder the venv is in cannot be entered.

    A package the installed release holds for that venv in its own folder
    (`.packages.resident`, from the release's pinned list) counts as held
    and is named. A package below its `>=` floor counts as lacking, so an
    environment older than requirements.txt gives a WARN. When another
    account than ea-bot holds the venv folder, the row says so. The fix
    is then the updater's run where the updater has a try to make (a
    release layout, a channel that is on, a fill it tries again), with
    the time of that try when it is not due. Where it has none (a plain
    tree, a package its pinned list does not cover), the row names no
    command: it names the install step for that environment and says the
    choice is the owner's, since the row never gives the owner or root a
    command on a path in ea-bot's home. The command as ea-bot names
    ea-bot's copy of requirements.txt; when that copy is not the release's
    list, the row says so. When
    the update that installed this release could not fill that folder,
    the row says why (the updater's status); when ea-bot's copy of the
    code is at another commit than the release, its processes do not take
    the folder, and the row says so. The fix then names the command that
    asks ea-bot's own Python which folder it takes."""
    import claude_cli
    import resident_packages as rpk
    try:
        lanes = _resident_home() / "ea-system"
    except KeyError:
        return
    venv, req = lanes / ".venv", REPO / "requirements.txt"
    gone = claude_cli.resident_venv_missing(venv, req)
    if gone is None:
        try:
            os.lstat(venv)
        except FileNotFoundError:
            _check_resident_system_python(lanes.parent, req)
        except OSError:
            pass
        else:
            if why := _broken_environment(venv):
                warn("ea-bot: packages", f"its Python environment {venv} does not work, so its processes run the "
                     f"system python3, which can lack packages: {why}",
                     'docs/SETUP.md, "Python packages in three places": step 2 builds it again')
        return
    held = rpk.supplied(REPO, venv)
    rec = rpk.record(REPO)
    lacks = list(gone)
    try:        # the floors too, where the environment reads
        sys.path.insert(0, str(REPO / "scripts" / "install"))
        import install_plan
        env = rpk.read_venv(venv)

        def version(name):
            return held.get(rpk.normalize(name)) or env.version(name)
        if env is not None:
            lacks = _lacking(install_plan.requirement_lines(req.read_text()), version)
    except Exception:
        pass
    notes = []
    if rec is not None and not held:
        notes.append("the installed release's packages for the assistant are for another environment "
                     f"({rec.get('prefix') or '?'}, {rec.get('python') or '?'})")
    elif held and release_packages.head_commit(str(lanes)) != rec.get("commit"):
        notes.append("its copy of the code is not at the installed release, so its processes do not take "
                     "the release's packages until the next update or deploy")
    ask = (f"; what its own Python takes: sudo -u ea-bot {venv / 'bin' / 'python3'} "
           f"{lanes / 'preprocessor' / 'release_packages.py'}") if rec is not None else ""
    if not lacks and not notes:
        ok("ea-bot: packages", "its Python environment holds every package in requirements.txt"
           + (f"; from the release's pinned list: {', '.join(f'{n} {v}' for n, v in sorted(held.items()))}"
              if held else ""))
        return
    if lacks:
        try:
            import update_status
            st = update_status.load_status(_private_dir()).get("resident_packages") or {}
            if st.get("why") and st.get("version") == update_status.installed(REPO).get("version"):
                notes.append(f"the update to {st['version']} did not install them: {str(st['why'])[:300]}"
                             + (f"; the updater tries again after {st['retry_after']}"
                                if st.get("retry_after") and st.get("final") is False else ""))
        except Exception:
            pass
    said = [f"its Python environment lacks {', '.join(lacks)}"] if lacks else []
    if gone:
        said.append("its lanes run on the system python3 until then")
    holder = claude_cli.resident_venv_holder(venv) if lacks else ""
    kind, fix = (claude_cli.resident_fix(venv, _live_tree(), _private_dir(),
                                         ea_dir or _owner_trust().ea_dir(), holder=holder)
                 if lacks else ("", ""))
    if holder:
        notes.append(f"the account {holder} holds that environment's folder, not ea-bot, so pip as ea-bot "
                     "cannot write there"
                     + ("; the updater fills the release's own folder for the assistant from its pinned list"
                        if kind == "updater" else ""))
    if lacks and not holder and not _same_list(lanes / "requirements.txt", req):
        notes.append("its copy of requirements.txt is not the release's list, so the command installs "
                     "what that copy names; the next update or deploy brings the copy to the release")
    warn("ea-bot: packages", "; ".join(said + notes),
         (fix if lacks else "python3 scripts/update.py status") + ask)


def _live_tree() -> Path:
    """The code tree as the updater names it, when this doctor is that
    tree's own (REPO is resolved, so on a release layout it is the release
    the link leads to, never the link); else REPO, a checkout the updater
    does not manage."""
    try:
        import update_status
        live = update_status.live_dir()
        if os.path.realpath(live) == os.path.realpath(REPO):
            return live
    except Exception:
        pass
    return REPO


def _same_list(copy: Path, release: Path) -> bool:
    """Whether ea-bot's copy of requirements.txt has the release's bytes.
    The copy is read as data, bounded, with no link followed; a copy that
    is missing or does not read is not the same."""
    try:
        want = release.read_bytes()
        fd = os.open(str(copy), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            return os.read(fd, len(want) + 1) == want
        finally:
            os.close(fd)
    except OSError:
        return False


def check_packages_here() -> None:
    """For a run of the doctor on the assistant account's own Python: which
    release folder this process takes (release_packages.explain), or why
    it takes the one that is there for it. No row for the owner, and none
    when the installed release holds no folder for the assistant."""
    info = release_packages.explain()
    if info.get("kind") == "resident":
        ok("packages: this Python", f"takes the installed release's packages for the assistant ({info['folder']})")
    elif info.get("why") not in ("", "own-tree", "none", "no-release"):
        warn("packages: this Python",
             f"takes no packages of the installed release: {info.get('detail') or info.get('why')} "
             f"({info['interpreter']['executable']}, {info['interpreter']['python']})",
             "the owner's doctor names what the assistant's environment lacks: python3 scripts/ea-doctor.py")


def check_updates(ea_dir: Path) -> None:
    """The updater (scripts/update.py, docs/updates.md): the installed
    version, the channel, the newest release on it, the last apply and any
    version held back. PASS or WARN: an install that does not update still
    works, so this row never fails it."""
    import update_status
    status, detail, fix = update_status.doctor_row(
        update_status.live_dir(), update_status.private_dir(), ea_dir)
    (ok if status == "PASS" else warn)("updates", detail, fix)


# project_dashboard.FALLBACK_FILE, spelled here so the doctor does not
# import the dashboard and its store (a test keeps the two equal).
DASH_FALLBACK_FILE = "dashboard-bind-fallback.json"


def check_dashboard_bind():
    """The dashboard leaves DASH_FALLBACK_FILE in the private dir while it
    serves 127.0.0.1 in place of the address the owner asked for
    (EA_DASH_BIND), because no EA_DASH_TOKEN was set
    (preprocessor/project_dashboard.py). Silent when the file is absent:
    with no EA_DASH_BIND and no token, this machine only is the default."""
    ot = _owner_trust()
    path = _private_dir() / DASH_FALLBACK_FILE
    try:
        doc = json.loads(ot.read_owner_file(path))
    except FileNotFoundError:
        return
    except (OSError, ValueError, ot.OwnerTrustError) as e:
        doc = {"why": f"fallback file unreadable: {e}"}
    if not isinstance(doc, dict):
        doc = {}
    wanted = doc.get("wanted") or "a non-loopback address"
    warn("dashboard: loopback fallback",
         f"asked for {wanted} with no EA_DASH_TOKEN; serving 127.0.0.1 only"
         + (f" since {doc['since']}" if doc.get("since") else ""),
         "scripts/set-secret.sh EA_DASH_TOKEN && systemctl --user restart ea-dashboard "
         "(type a long random value at the hidden prompt); or remove EA_DASH_BIND to serve "
         "this machine only (docs/SETUP.md 'Project dashboard')")


def check_profile_name(ea_dir: Path, asked: str | None, ci: bool) -> None:
    """An old name typed on the command line, or stored in ea-config.json:
    one WARN each, with the rename. The doctor changes nothing; the rename
    asks for a yes (ea_config.py normalize-profile)."""
    try:
        import ea_config
    except Exception:
        return
    if asked in ea_config.LEGACY_PROFILES and asked not in ea_config.PROFILES:
        mode = ea_config.profile_name(asked)[0]
        warn("profile name", f"--profile {asked} is an old name; it means {mode} now",
             f"pass --profile {mode}")
    if ci:
        return
    stored = ea_config.stored_config(ea_dir / "config" / "ea-config.json")
    mode, _, legacy = ea_config.resolve_profile(stored)
    if legacy:
        warn("profile name", f"ea-config.json stores the old name {stored.get('profile')!r}; "
                             f"it works as {mode!r} and nothing is lost",
             "rename it, after a yes: python3 preprocessor/ea_config.py normalize-profile")


def check_reports(ea_dir: Path) -> None:
    """Without a chat a report is a file: say when one comes and how to
    ask for one now."""
    try:
        import ea_config
        schedule = ea_config.get_report_schedule(ea_dir / "config" / "ea-config.json")
    except Exception:
        schedule = "weekdays"
    when = {"weekdays": "each weekday at 4 AM", "daily": "each day at 4 AM",
            "none": "only when you ask"}[schedule]
    ok("reports", f"{when} (reports.schedule {schedule}), in {ea_dir}/state/reports/; "
                  "a briefing now: ./run-agent.sh morning-briefing --now")


CRON_BLOCK_BEGIN = "# >>> EA System setup.sh"
# cron starts every job with this PATH (Vixie cron, macOS's too).
CRON_DEFAULT_PATH = "/usr/bin:/bin"


def _cron_block_path(text: str) -> str:
    """The PATH cron gives the first job of the EA block: the default, as
    changed by the last PATH= line above that job (cron hands an assignment
    to the lines below it)."""
    path, inside = CRON_DEFAULT_PATH, False
    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith(CRON_BLOCK_BEGIN):
            inside = True
            continue
        m = re.match(r"PATH\s*=\s*(.*)$", s)
        if m:
            path = m.group(1).strip().strip('"').strip("'")
        elif inside and s and not s.startswith("#"):
            break
    return path


def _python_version(py: str) -> tuple[int, int] | None:
    try:
        r = subprocess.run([py, "-I", "-c", "import sys; print('%d %d' % sys.version_info[:2])"],
                           capture_output=True, text=True, timeout=20)
        major, minor = r.stdout.split()
        return int(major), int(minor)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def check_cron_python(text: str, system: str | None = None, version_of=_python_version) -> None:
    """macOS: cron starts each job with PATH=/usr/bin:/bin, where python3 is
    Apple's 3.9, below the floor, so every python3 line and run-agent.sh's
    Python failed under cron on the test Mac until setup.sh named a python3
    in its block. The assistant's scheduled runs get the same PATH and
    cannot enter the owner's home, so the block also names, first or second,
    the folder of the Python setup filled; a block without it is a WARN. The
    service file names that folder, and one from before it did is no answer,
    so then the Python itself is asked, as the root step does.
    Linux's /usr/bin/python3 is the one the install uses."""
    import platform
    if (system or platform.system()) != "Darwin":
        return
    name = "crontab: python3 for the jobs"
    path = _cron_block_path(text)
    py = shutil.which("python3", path=path)
    ver = version_of(py) if py else None
    if ver is None or not (3, 10) <= ver <= (3, 14):
        shown = f"{py} ({ver[0]}.{ver[1]})" if py and ver else (py or "no python3")
        fail(name, f"cron runs the EA's python3 lines with {shown}, which cannot run them: "
                   "no scheduled job works",
             "./scripts/install/setup.sh --install-cron (its block names the python3 install.sh "
             "recorded), or sudo bash deploy/apply-host.sh")
        return
    import resident_python
    lead = CRON_BLOCK_BEGIN in text and (resident_python.installed_dir() or resident_python.bin_dir())
    if lead and lead not in path.split(":")[:2]:
        warn(name, f"{py} ({ver[0]}.{ver[1]}) runs your jobs, but the assistant's scheduled runs can take "
                   f"another python3 than the one in {lead}, which holds the packages",
             "sudo bash deploy/apply-host.sh (it writes the block again with that folder)")
        return
    ok(name, f"{py} ({ver[0]}.{ver[1]})")


def check_cron_health_check(text: str) -> None:
    """A crontab from before setup wrote the health check has no line for
    it, and an update does not change the crontab."""
    sys.path.append(str(REPO / "scripts" / "install"))  # appended: shadows nothing
    import install_plan
    if not install_plan.HEALTH_CHECK.search(text):
        master = Path.home() / "crontab.master"  # setup writes no line there
        warn("crontab: health check", "no line runs it, so nothing tells you when the bot or a job stops",
             "./scripts/install/setup.sh --install-cron" + (f", then crontab -l > {master}" if master.exists() else ""))


def check_cron():
    # The owner's copy in the home directory, the file the sentinel compares
    # against (sentinel.CRONTAB_MASTER), not one in the repo.
    master = Path.home() / "crontab.master"
    if not master.exists():
        # A new install has no master yet: the schedule is the block
        # setup.sh writes. A container has no crontab by design.
        if not _in_container():
            try:
                r = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
            except OSError:  # no crontab program: nothing here reads a schedule
                r = subprocess.CompletedProcess([], 0, stdout=CRON_BLOCK_BEGIN)
            if r.returncode != 0 or CRON_BLOCK_BEGIN not in r.stdout:
                what = "no crontab installed" if r.returncode != 0 else \
                    "the crontab has no EA System block"
                fail("crontab", f"{what}: no briefings or ledger upkeep will run",
                     "sudo bash deploy/apply-host.sh (it installs the lines), or "
                     "./scripts/install/setup.sh --install-cron")
                return
            check_cron_python(r.stdout)
            check_cron_health_check(r.stdout)
        warn("crontab.master", f"{master} missing (the cron schedule the sentinel compares against)",
             f"crontab -l > {master}")
        return
    r = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    if r.returncode == 0:
        check_cron_python(r.stdout)
        check_cron_health_check(r.stdout)
    if r.returncode != 0:
        fail("crontab", "no crontab installed", f"crontab {master}")
        return
    want = [ln.strip() for ln in master.read_text().splitlines()
            if ln.strip() and not ln.strip().startswith("#")]
    have = {ln.strip() for ln in r.stdout.splitlines()
            if ln.strip() and not ln.strip().startswith("#")}
    missing = [ln for ln in want if ln not in have]
    extra = sorted(have - set(want))
    detail = ""
    if missing or extra:
        detail = (f"{len(extra)} line(s) only installed, {len(missing)} only in master, "
                  f"e.g. {(extra or missing)[0][:70]}")
    (ok if not detail else fail)("crontab matches crontab.master", detail,
                                 f"if the installed lines are intended, crontab -l > {master}; "
                                 f"if master is, crontab {master}")


# ── main ──────────────────────────────────────────────────────────────

_LISTS = (REQUIRED_CONFIG, OPTIONAL_CONFIG, REQUIRED_ENV, OPTIONAL_ENV, REQUIRED_SECRETS)


def configure(ea_dir: Path, profile: str | None = None, ci: bool = False) -> str:
    """Set the globals the checks read for this install: the mode (the
    argument with an old name mapped, else ea-config.json, else assistant), the chat frontend (the
    owner-private chat.json when it passes the checks, else the ea-config.json
    block, which `ci` always uses) and the lists that follow from them.
    Starts from the module defaults each time. Returns the profile."""
    global NEEDS_CHAT, NEEDS_CALENDAR, DRAFTING, REQUIRED_CONFIG, OPTIONAL_CONFIG, REQUIRED_ENV, OPTIONAL_ENV, REQUIRED_SECRETS
    global CHAT_FRONTEND, CHAT_CFG
    REQUIRED_CONFIG, OPTIONAL_CONFIG, REQUIRED_ENV, OPTIONAL_ENV, REQUIRED_SECRETS = _LISTS
    try:
        import ea_config
        path = ea_dir / "config" / "ea-config.json"
        # A named mode, or the stored one with the switch an old name implies.
        asked = profile
        profile = (ea_config.profile_name(asked)[0] if asked
                   else ea_config.resolve_profile(ea_config.stored_config(path))[0])
        features = ea_config.profile_features(asked, path)
    except Exception:
        profile = profile if profile in ("reviewer", "assistant", "collaborator") else "assistant"
        features = {"chat": profile != "reviewer", "buttons": profile != "reviewer"}
    NEEDS_CHAT = bool(features["chat"])
    # ea_config.py has no calendar feature of its own: the Create button
    # is what makes a real event, so `buttons` decides.
    NEEDS_CALENDAR = bool(features["buttons"])
    DRAFTING = bool(features.get("drafting", True))
    try:
        import ea_config
        # The owner's view: the private chat.json when it passes the checks
        # (what the bot uses), else the ea-config.json block.
        owner_block = None if ci else _trusted_chat_block()
        CHAT_CFG = (ea_config.chat_from_block(owner_block) if owner_block is not None
                    else ea_config.get_chat(ea_dir / "config" / "ea-config.json"))
        CHAT_FRONTEND = str(CHAT_CFG.get("frontend") or "slack")
    except Exception:
        CHAT_CFG, CHAT_FRONTEND = {}, "slack"
    if NEEDS_CHAT and CHAT_FRONTEND != "slack":
        # Another frontend carries the chat: the Slack env, the Slack
        # scheduling channel and the webhooks are not checked at all, and
        # the secrets follow the frontend.
        REQUIRED_CONFIG = tuple(c for c in REQUIRED_CONFIG if c != "slack_webhooks.json")
        OPTIONAL_ENV = tuple(e for e in OPTIONAL_ENV if e != "EA_SCHED_CHANNEL_ID")
        REQUIRED_ENV = ()
        REQUIRED_SECRETS = FRONTEND_SECRETS.get(CHAT_FRONTEND, ())
    if not NEEDS_CHAT:
        # No chat platform: no chat key is asked for, required or optional.
        REQUIRED_CONFIG = tuple(c for c in REQUIRED_CONFIG if c not in SLACK_CONFIG)
        OPTIONAL_CONFIG = OPTIONAL_CONFIG + SLACK_CONFIG
        OPTIONAL_ENV = tuple(e for e in OPTIONAL_ENV if e != "EA_SCHED_CHANNEL_ID")
        REQUIRED_ENV = ()
        REQUIRED_SECRETS = ()
    return profile


def main() -> int:
    ap = argparse.ArgumentParser(description="EA install checklist (read-only)")
    ap.add_argument("--ci", action="store_true", help="templates only; no system or network checks")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--share", action="store_true",
                    help="mask addresses, account names, hosts and ids in the output, for "
                         "pasting into a public issue")
    ap.add_argument("--ea-dir", default=os.environ.get("EA_DIR", str(Path.home() / ".ea")))
    ap.add_argument("--profile", default=None,
                    choices=("reviewer", "assistant", "collaborator", "email", "review-only"),
                    help="mode to check against: reviewer, assistant or collaborator (default: "
                         "ea-config.json, else assistant; an old name reads as its mode)")
    ap.add_argument("--probe-claude", action="store_true",
                    help="spend one Haiku call as ea-bot to prove claude -p still runs on the "
                         "subscription login")
    ap.add_argument("--probe-codex", action="store_true",
                    help="spend one short call on ea-bot's Codex, and one on your own where it "
                         "sorts your mail, to prove that each is signed in and answers")
    ap.add_argument("--expect-missing", default="", metavar="NAME,NAME,...",
                    help="check names (or prefixes of them) that may FAIL: exit 0 when every "
                         "FAIL matches one, as an install test with no accounts expects "
                         "(docs/install-testing.md lists the names)")
    a = ap.parse_args()
    ea_dir = Path(a.ea_dir)
    readable = a.ci or not login_before_root_step(ea_dir)
    if readable:
        profile = configure(ea_dir, a.profile, a.ci)
        ok("profile", profile)
        check_profile_name(ea_dir, a.profile, a.ci)
        if not DRAFTING:
            ok("drafting", 'off ("drafting": false): no reply drafts are written')
        if not NEEDS_CHAT:
            check_reports(ea_dir)
        if NEEDS_CHAT:
            check_frontend(a.ci)
    check_repo()
    check_templates()
    if readable and not a.ci:
        check_users_and_dirs(ea_dir)
        check_config(ea_dir)
        check_pause(ea_dir)
        check_install_overlay(ea_dir)
        if NEEDS_CHAT:
            check_private(ea_dir)
        env = check_env(ea_dir)
        check_backends(ea_dir)
        check_owner_identity()
        check_decision_record()
        check_auth(ea_dir, env)
        check_native_accounts(ea_dir)
        check_outlook_web_path(env)
        check_owner_trust(ea_dir)
        check_resident_trust(ea_dir)
        check_chat(env)
        check_services()
        check_dashboard_bind()
        check_hardening()
        check_mediator_guard()
        check_decks(ea_dir)
        check_plugins(ea_dir)
        check_plugin_secret_rotation(ea_dir)
        check_remote_llm()
        check_privacy_rules()
        check_pdf_reader()
        check_chat_reads()
        check_model_routing()
        check_codex_confined()
        if not NEEDS_CHAT:
            check_push()
        check_cron()
        check_persistence_digest()
        check_logs(ea_dir)
        check_updates(ea_dir)
        check_resident_packages(ea_dir)
        check_packages_here()
        if a.probe_claude:
            check_claude_probe()
        if a.probe_codex:
            check_codex_probe()
    fails = [r for r in RESULTS if r["status"] == "FAIL"]
    warns = [r for r in RESULTS if r["status"] == "WARN"]
    infos = [r for r in RESULTS if r["status"] == "INFO"]
    # An expected miss is a FAIL whose name starts with one of the given
    # names; the exit code counts only the others. A name that matched no
    # FAIL is reported, not an error: in the reviewer mode the EA-Managed
    # calendar is a WARN, and naming it still reads right.
    expected = [n.strip() for n in a.expect_missing.split(",") if n.strip()]
    unexpected = [r for r in fails if not any(r["name"].startswith(n) for n in expected)]
    unmatched = [n for n in expected if not any(r["name"].startswith(n) for r in fails)]
    out: list[str] = []
    if a.json:
        doc = {"results": RESULTS, "fail": len(fails), "warn": len(warns), "info": len(infos),
               "pass": len(RESULTS) - len(fails) - len(warns) - len(infos)}
        if expected:
            doc["expected_missing"] = expected
            doc["unexpected_fail"] = [r["name"] for r in unexpected]
            doc["expected_missing_unmatched"] = unmatched
        out.append(json.dumps(doc, indent=1))
    else:
        mark = {"PASS": "  ok  ", "INFO": " info ", "WARN": " warn ", "FAIL": " FAIL "}
        out.append(header())
        for r in RESULTS:
            line = f"[{mark[r['status']]}] {r['name']}"
            if r["detail"]:
                line += f"  ({r['detail']})"
            out.append(line)
            if r["status"] in ("WARN", "FAIL") and r["fix"]:
                out.append(f"           fix: {r['fix']}")
        out.append(f"\n{len(RESULTS) - len(fails) - len(warns) - len(infos)} ok, {len(warns)} warn, {len(fails)} FAIL"
                   + (f", {len(infos)} info" if infos else "")
                   + ("" if a.ci else f"  ({ea_dir})"))
        if expected:
            out.append(f"expected missing: {', '.join(expected)}"
                       + (f"; did not fail: {', '.join(unmatched)}" if unmatched else ""))
            out.append("unexpected FAIL: " + ", ".join(r["name"] for r in unexpected)
                       if unexpected else "no unexpected FAIL")
        if a.share:
            out.append("(--share: addresses, account names, hosts and ids masked)")
    text = "\n".join(out)
    print(share_mask(text) if a.share else text)
    return 1 if unexpected else 0


if __name__ == "__main__":
    sys.exit(main())
