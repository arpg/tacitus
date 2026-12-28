#!/usr/bin/env python3
"""Sign in to a hosted model again from the chat (docs/security-model.md,
"AI sign-in from the chat"). PROVIDERS holds what differs between Codex and
Claude; the card, its one tap and the run around a sign-in are the same.

A Codex sign-in is a device code: the owner's Codex asks OpenAI for a link
and a code, the owner opens the link on any device, signs in and types the
code there, and OpenAI then hands the login to the program that asked. The
approval goes to whoever made the code. So the link and the code that the
owner reads on a card come from this module alone, and it takes them only
from a program that the assistant's account cannot change:

  - the program is the owner's own Codex (hosted_text.owner_binary), on a
    path that no other account can lead elsewhere (owner_trust.held_path).
    Behind npm's launcher it is the program that the launcher would start.
    On a Mac it is the one that the setup step checked
    (hosted_text.owner_checked). In the Docker install it is the image's
    own Codex, which root owns (codex_confined.image_program). An install
    with no such program signs in at the computer, and the reply names that
    step;
  - it runs with a settings folder of its own, made new for this one
    sign-in in the owner-private directory. `codex login` ends the login of
    the folder it runs in before it asks for a new one, so the working
    login is never in that folder;
  - only the provider's exact link and a code of its exact form go on a
    card. Any other link in the link's place, or another form of code, ends
    the sign-in.

The finished login goes into the settings folder of the account that needs
it: the assistant's as the assistant's account, the owner's as the owner.
It is written to a new file beside the old one and renamed onto it, with no
link followed, so the old login stands until the new one is whole and the
program that made it has said that it is signed in.

A Claude sign-in goes the other way round, and Claude Code does all of it,
as in a terminal (claude_login.py). `claude auth login` runs as the account
that needs the login, with that account's own home, and prints a link to
Anthropic's page. The owner signs in there and gets a code, and the card
takes it. The code goes from the owner's request to that program's stdin
(LiveSettings, Live.give, _paste_sign_in) and to no command line, variable,
file, log, message or error text. Claude Code exchanges it and keeps its own
login; no file of a login is read, copied or moved here. An attempt that ends
before the code is sent, or whose code is turned down, leaves the login before
it as it was. Once Claude Code has the code it may finish, so an attempt that
is cut off after that looks at what is there and says it. The assistant's
account can change its own copy of Claude Code, and it can use its own login
anyway, so its copy signs in for that account alone, and only a link to
Anthropic's sign-in page goes on the card.

What starts one: the owner's own tap on the card's button, with a one-time
token bound to that card (graph_actions.py request-confirm), like the
Outlook sign-in (outlook_signin.py). One sign-in runs at a time. `run` is
the bot's child, and the end of its stdin (Cancel, or a bot that stopped)
ends the program and removes its folder. The bot ends a child that is past
its time, so one that hangs keeps no later sign-in waiting.

The link and the code are kept in the bot's memory while they work and in
no file, log or notification; the program's own output is in none either.
The audit log (`hosted-signin.log` in the owner's log folder) has the time,
the step and whether the account changed.

    python3 preprocessor/hosted_signin.py run    the request on stdin:
        {"token": ..., "nonce": ...}; prints one JSON object a line
"""
from __future__ import annotations

import functools
import json
import os
import platform
import re
import secrets
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_packages  # noqa: E402,F401  (this release's pinned packages first, docs/updates.md)
import brand as _brand  # noqa: E402
import owner_trust as _owner_trust  # noqa: E402

# How long a posted card takes its one tap, and how long the provider's
# code works.
CARD_TTL_S = 24 * 3600
CODE_TTL_S = 15 * 60
# How long the program has to give its code, and to end by itself once the
# code's time is up.
CODE_WAIT_S = 60
GRACE_S = 20
# How long the checks of a new Claude login may take, each a short run.
PROVE_S = 300
# How long Claude Code gets to finish with a code it has, after Cancel.
FINISH_S = 10
# From how long before its end a login is worth a new one.
SOON_S = 7 * 24 * 3600
# The longest code that a person may paste.
PASTE_MAX = 1000
# How long the bot waits for its child besides: for the checks and the save
# around a login, and after Cancel.
AROUND_S = 180
CANCEL_S = 60
# The one-time token's action (graph_actions.py request-confirm).
TOKEN_ACTION = "hosted_sign_in"
SUBDIR = "hosted-signin"
CARDS_FILE = "cards.json"
SIGNED_IN_FILE = "signed-in.json"
AUDIT_LOG = "hosted-signin.log"
OUTPUT_MAX = 64 * 1024
LOGIN_MAX = 256 * 1024

_NONCE_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{15,63}")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


@dataclass(frozen=True)
class Provider:
    """What one provider's sign-in needs that another's does not."""
    key: str            # its name in the routing table
    name: str           # its name to a person
    company: str        # who shows the page behind the link
    link: str           # the one link it may give
    code: re.Pattern    # the form of its code
    args: tuple         # the program's arguments
    home_var: str       # the variable that names its settings folder
    settings: str       # the settings file of the new folder
    login_file: str     # where the program leaves the login
    help: str           # what to do when the page turns the code down
    paste: bool = False     # the page gives the code, and the program takes it
    launcher: bool = False  # npm puts a script in front of the program
    needs_check: bool = False   # in a container, only after the check of codex_confined.py


PROVIDERS = {
    "codex": Provider(
        key="codex", name="Codex", company="OpenAI",
        link="https://auth.openai.com/codex/device",
        code=re.compile(r"[A-Z0-9]{4}-[A-Z0-9]{4,5}"),
        args=("login", "--device-auth"),
        home_var="CODEX_HOME",
        # The login in a file, whatever this release's default is: a
        # keyring's cannot be handed to the other account.
        settings='cli_auth_credentials_store = "file"\n',
        login_file="auth.json",
        help="If the page does not take codes, turn on device code sign-in in ChatGPT, under "
             "Settings, Security, and start again.",
        launcher=True, needs_check=True),
    "claude": Provider(
        key="claude", name="Claude", company="Anthropic", link="", code=re.compile(r"[!-~]{1,%d}" % PASTE_MAX),
        args=("auth", "login"), home_var="", settings="", login_file="", help="", paste=True),
}

# The sign-in page that Claude Code links to, in the forms its releases print.
CLAUDE_LINK_RE = re.compile(
    r"https://(?:claude\.ai/oauth|claude\.com/cai/oauth)/authorize\?[A-Za-z0-9._~%+=&:/-]{1,2000}")

# What Claude Code prints each time it waits for the code. It prints this
# once more after a paste that it does not take, below its reason.
PASTE_PROMPT = "Paste code here"

# What a person calls each provider's sign-in.
NAMES = {"codex": "codex", "chatgpt": "codex", "claude code": "claude", "claude": "claude"}
# "connect Codex", "please reconnect Codex", "sign in to Codex again", "log
# in to ChatGPT".
COMMAND_RE = re.compile(
    r"^\s*(?:please\s+)?(?:(?:re)?connect(?:\s+to)?|(?:sign|log)[\s-]?in(?:\s+again)?(?:\s+to)?)\s+(?:my\s+)?"
    r"(?P<name>" + "|".join(NAMES) + r")(?:\s+again)?(?:,?\s+please)?\s*[.!]?\s*$", re.I)


class Refused(Exception):
    """A step that cannot go on; `text` is the chat line."""

    def __init__(self, text: str, why: str = "refused"):
        super().__init__(why)
        self.text, self.why = text, why


def parse_command(text: str) -> str:
    """The provider that `text` asks to sign in to ("connect Codex"), or ''."""
    m = COMMAND_RE.match(text or "")
    return NAMES[m.group("name").lower()] if m else ""


def words(key: str) -> str:
    """What a person says, and a button sends, to get the card."""
    return f"connect {PROVIDERS[key].name}"


# ── where it keeps things (all owner-private) ────────────────────────

def _base(private: Path | None = None) -> Path:
    return Path(private or _owner_trust.private_dir()) / SUBDIR


def _dir() -> Path:
    """The owner-private folder, made 0700 when missing; refused when it
    fails the owner checks."""
    d = _base()
    d.mkdir(mode=0o700, exist_ok=True)
    _owner_trust.check_owner_dir(d)
    return d


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(_owner_trust.read_owner_file(path))
    except (ValueError, OSError, _owner_trust.OwnerTrustError):
        return {}
    return data if isinstance(data, dict) else {}


def audit(event: str, **fields) -> None:
    """One line in the owner's audit log: the time, the step and plain
    facts. Never a code, a link, a login or an address."""
    try:
        from log_paths import owner_log
        line = json.dumps({"at": datetime.now().astimezone().isoformat(timespec="seconds"),
                           "event": event, **fields}, sort_keys=True)
        fd = os.open(owner_log(AUDIT_LOG), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, (line + "\n").encode("utf-8"))
        finally:
            os.close(fd)
    except Exception as e:  # noqa: BLE001 - the step's own answer stands
        print(f"hosted_signin: audit line not written: {type(e).__name__}", file=sys.stderr)


def _require_owner() -> None:
    if not _owner_trust.is_owner_process():
        raise Refused(":x: Only you can sign in, from your own chat.", "not the owner")


# ── the card's one tap ───────────────────────────────────────────────

def _cards_update(fn) -> None:
    def change(old: str) -> str:
        try:
            cards = json.loads(old or "{}")
        except ValueError:
            cards = {}
        cards = cards if isinstance(cards, dict) else {}
        now = time.time()
        cards = {k: v for k, v in cards.items()
                 if isinstance(v, dict) and isinstance(v.get("at"), (int, float))
                 and now - v["at"] < 2 * CARD_TTL_S}
        fn(cards, now)
        return json.dumps(cards, indent=1)
    _owner_trust.update_owner_file(_dir() / CARDS_FILE, change)


def new_card(key: str, accounts: list[str], title: str = "", lines: list[str] | tuple = ()) -> str:
    """A nonce for one new card, recorded live with what its tap signs in
    and the words on it. Never starts with '-', so no command line reads it
    as a flag."""
    nonce = secrets.token_urlsafe(18)
    while not _NONCE_RE.fullmatch(nonce):
        nonce = secrets.token_urlsafe(18)
    _cards_update(lambda cards, now: cards.__setitem__(
        nonce, {"state": "live", "at": now, "provider": key, "accounts": list(accounts),
                "title": title, "lines": list(lines)}))
    return nonce


def _move(nonce: str, want: str, to: str, **more) -> tuple[str, dict]:
    """Move the card from `want` to `to` under the lock, with `more` in its
    row. Returns ("ok", its row), or why not: "used", "cancelled",
    "expired", "unknown"."""
    out: list = ["unknown", {}]

    def fn(cards, now):
        row = cards.get(nonce) if _NONCE_RE.fullmatch(nonce or "") else None
        if not row:
            return
        if now - row["at"] > CARD_TTL_S:
            out[0] = "expired"
        elif row.get("state") == want:
            row.update(more, state=to, changed=now)
            out[:] = ["ok", dict(row)]
        else:
            out[0] = "cancelled" if row.get("state") == "cancelled" else "used"
    _cards_update(fn)
    return out[0], out[1]


def claim_card(nonce: str, channel: str = "", msg_id: str = "") -> str:
    """The tap's claim: "ok" once for a live card younger than CARD_TTL_S,
    else why not. A second tap, a redelivered one or one after a restart
    finds the card claimed. `channel` and `msg_id` say where the card is,
    for cut_off_cards."""
    return _move(nonce, "live", "claimed", channel=channel, id=msg_id)[0]


def card_provider(nonce: str) -> str:
    """The provider the card was made for, '' for no such card. The record
    says it, never the button's value."""
    key = str((_read_json(_base() / CARDS_FILE).get(nonce) or {}).get("provider") or "")
    return key if key in PROVIDERS else ""


def card_words(nonce: str) -> tuple[str, list[str]]:
    """The title and the lines the card was made with, for the card drawn
    again."""
    row = _read_json(_base() / CARDS_FILE).get(nonce)
    row = row if isinstance(row, dict) else {}
    return str(row.get("title") or ""), [str(x) for x in row.get("lines") or []]


def card_accounts(nonce: str) -> list[str]:
    """The accounts the card signs in, in their order."""
    row = _read_json(_base() / CARDS_FILE).get(nonce)
    return [str(a) for a in (row.get("accounts") or [])] if isinstance(row, dict) else []


def end_card(nonce: str) -> None:
    """The tapped card's sign-in is over, however it ended."""
    def fn(cards, now):
        if cards.get(nonce, {}).get("state") in ("claimed", "begun"):
            cards[nonce].update(state="ended", changed=now)
    _cards_update(fn)


def cut_off_cards() -> list[dict]:
    """For the bot's start, when no sign-in runs: the cards whose sign-in a
    stop of the bot cut off, each {"provider", "channel", "id", "sent"}
    ("sent": the program had the code by then), and what those left behind
    removed."""
    out: list[dict] = []

    def fn(cards, now):
        for row in cards.values():
            if row.get("state") in ("claimed", "begun"):
                row.update(state="ended", changed=now)
                if row.get("channel") and row.get("id") and row.get("provider") in PROVIDERS:
                    out.append({**{k: row[k] for k in ("provider", "channel", "id")},
                                "sent": row.get("sent") is True})
    if (_base() / CARDS_FILE).exists():
        _cards_update(fn)
    remove_old_folders()
    return out


def release_card(nonce: str) -> None:
    """The claim taken back: another sign-in runs, so this card stays live."""
    _move(nonce, "claimed", "live")


def drop_card(nonce: str) -> str:
    """Cancel: "ok" when the card was still live."""
    return _move(nonce, "live", "cancelled")[0]


def card_live(nonce: str) -> bool:
    """The card still waits for its tap."""
    row = _read_json(_base() / CARDS_FILE).get(nonce)
    return isinstance(row, dict) and row.get("state") == "live" \
        and time.time() - float(row.get("at") or 0) < CARD_TTL_S


# ── the program that may show a code ─────────────────────────────────

def _search_path(exe: str) -> str:
    """PATH for the program: its own folder (on a Mac npm's launcher is a
    node script and node can be beside it), then the system's."""
    extra = ["/opt/homebrew/bin"] if sys.platform == "darwin" else []
    return os.pathsep.join([str(Path(exe).parent), *extra, "/usr/local/bin", "/usr/bin", "/bin"])


def _only_ours(path: str) -> bool:
    """No other account can change the file at `path`, or lead the path to
    another one."""
    try:
        real, held = _owner_trust.held_path(path)
        st = os.stat(real)
    except OSError:
        return False
    return held and stat.S_ISREG(st.st_mode) and _owner_trust._others_cannot_add(st)


def _behind_launcher(exe: str) -> str:
    """The program that npm's launcher `exe` starts, '' when it is not found
    where npm puts it for this kind of computer."""
    pkg = Path(os.path.realpath(exe)).parent.parent
    kind = {"arm64": "aarch64", "amd64": "x86_64"}.get(platform.machine().lower(), platform.machine().lower())
    for at, near in ((pkg, "node_modules/@openai/codex-*/vendor"), (pkg.parent, "codex-*/vendor"), (pkg, "vendor")):
        for found in sorted(at.glob(f"{near}/{kind}-*/bin/codex")):
            return str(found)
    return ""


def _is_script(path: str) -> bool:
    with open(path, "rb") as fh:
        return fh.read(2) == b"#!"


def trusted_program(key: str) -> str:
    """The program whose link and code the owner can trust, or '' when this
    computer has none that the assistant's account cannot change."""
    import claude_login
    import hosted_text
    exe = {"codex": hosted_text.owner_binary, "claude": claude_login.owner_binary}[key]()
    if not exe or _owner_trust.inside_roots(exe, _owner_trust.resident_roots()):
        return ""
    if sys.platform == "darwin":
        # Homebrew's folder belongs to a group, so the path alone says
        # nothing there: the setup step's record of the file does.
        return exe if hosted_text.owner_checked(exe) else ""
    if not _only_ours(exe):
        return ""
    try:
        if _is_script(exe):
            if not PROVIDERS[key].launcher:
                return ""
            # The launcher starts another file, and that one makes the code:
            # it is checked as well, and run in the launcher's place.
            exe = _behind_launcher(exe)
    except OSError:
        return ""
    return exe if exe and _only_ours(exe) else ""


def at_the_computer(key: str, account: str = "") -> str:
    """The step on the computer, where the chat has no sign-in to offer."""
    import codex_login as cl
    if PROVIDERS[key].paste:
        import claude_login
        return (f"This sign-in is done at the computer: `{claude_login.sign_in_command(account or cl.ASSISTANT)}`. "
                f"If someone set {_brand.product()} up for you, ask them.")
    return (f"On this computer, the {PROVIDERS[key].name} sign-in is done at the computer: "
            f"`{cl.sign_in_command(account or cl.ASSISTANT)}`. It shows a link and a code. If someone "
            f"set {_brand.product()} up for you, ask them.")


def _container_first(p: Provider) -> str:
    """In the Docker install, what a person does before a sign-in there is
    any use, '' when nothing is and on a computer that is no container.
    Codex runs there only with the settings that let it make its sandbox,
    after a check that passed, and only those settings give ea-bot a volume
    that keeps its login (docs/docker.md, Codex)."""
    import codex_confined as cc
    if not p.needs_check or not cc.in_image():
        return ""
    import codex_harness
    import hosted_failure
    trouble = cc.image_program_trouble()
    why = f"{cc.REFUSED}: {trouble}" if trouble else cc.container_refusal()
    if why and (why != cc.REFUSED or cc.picked(p.key)):
        return hosted_failure.ended(why, p.name, again=f"say `{words(p.key)}`")
    kept = os.path.ismount(codex_harness.BOT_HOME / ".codex")
    if not why and kept:
        return ""
    line = "" if kept else "put the line `COMPOSE_FILE=compose.codex.yaml` in the file `.env`. Then "
    return (f":information_source: {p.name} is not turned on here yet. On {_brand.product()}'s computer, {line}run "
            f"`docker compose run --rm setup` and pick {p.name}. It says what to do next. If someone set "
            f"{_brand.product()} up for you, ask them.")


def available(key: str, account: str = "") -> tuple[bool, str]:
    """Whether the sign-in works from the chat here, and what to do when it
    does not, for `account`. Asks no program anything."""
    if key not in PROVIDERS:
        return False, ":x: I have no sign-in for that."
    try:
        first = _container_first(PROVIDERS[key])
        if first:
            return False, first
        if _owner_trust.is_owner_process() and (
                _claude_here(account) if PROVIDERS[key].paste else trusted_program(key)):
            return True, ""
    except Exception as e:  # noqa: BLE001 - what cannot be checked is not used
        print(f"hosted_signin: the program was not checked: {type(e).__name__}", file=sys.stderr)
    return False, ":information_source: " + at_the_computer(key, account)


def repairs(key: str, account: str) -> bool:
    """Whether the card of `connect <service>` can sign `account` in here. The
    owner's is offered only where this process sees that it has work: in the
    Docker install the bot's container has no volume for it."""
    import claude_login
    import codex_login
    login = claude_login if PROVIDERS[key].paste else codex_login
    return available(key, account)[0] and (account != codex_login.OWNER or login.owner_used())


def _claude_here(account: str) -> bool:
    """Claude Code can sign `account` in from the chat. On a Mac it keeps a
    login in the keychain, which a program in the background may not open, so
    there the step is at the computer. The owner's own copy is held to the
    same checks as the owner's Codex."""
    import claude_login
    if sys.platform == "darwin":
        return False
    return bool(trusted_program("claude") if account == claude_login.OWNER
                else claude_login.program(claude_login.ASSISTANT))


# ── the login file of an account ─────────────────────────────────────

# Runs as the account whose folder it is, so a link that account puts there
# leads to nothing it could not write itself. Prints one word.
_STORE = r'''
import base64, json, os, re, secrets, stat, sys
mode, path, name, limit = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
D = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
os.umask(0o077)
def say(word):
    print(word)
    raise SystemExit(0)
def read(dfd, what):
    try:
        fd = os.open(what, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dfd)
    except OSError:
        return b""
    with os.fdopen(fd, "rb") as fh:
        return fh.read(limit) if stat.S_ISREG(os.fstat(fd).st_mode) else b""
def who(raw):
    try:
        doc = json.loads(raw)
        tokens = doc["tokens"]
        part = str(tokens["id_token"]).split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        auth = claims.get("https://api.openai.com/auth") or {}
        user = auth.get("chatgpt_user_id") or auth.get("user_id") or claims.get("sub")
        return (user, tokens.get("account_id") or auth.get("chatgpt_account_id")) if user else None
    except Exception:
        return None
try:
    hfd = os.open(os.path.dirname(path), D)
    if mode == "save":
        try:
            os.mkdir(os.path.basename(path), 0o700, dir_fd=hfd)
        except FileExistsError:
            pass
    dfd = os.open(os.path.basename(path), D, dir_fd=hfd)
except FileNotFoundError:
    say("none")
except OSError:
    say("folder")
st = os.fstat(dfd)
if st.st_uid != os.geteuid() or st.st_mode & 0o002:
    say("folder")
top = re.split(r"(?m)^\s*\[", read(dfd, "config.toml").decode("utf-8", "replace"))[0]
store = re.search(r"""(?m)^\s*cli_auth_credentials_store\s*=\s*["'](\w+)["']""", top)
if store and store.group(1) != "file":
    say("keyring")
def before():
    try:
        os.stat(name, dir_fd=dfd, follow_symlinks=False)
    except FileNotFoundError:
        return "none"
    except OSError:
        return "unread"
    if who(old):
        return "there"
    try:
        return "key" if json.loads(old).get("OPENAI_API_KEY") else "unread"
    except Exception:
        return "unread"
old = read(dfd, name)
was = before()
if mode == "look":
    say(was)
new = sys.stdin.buffer.read(limit + 1)
if not who(new) or len(new) > limit:
    say("bad")
tmp = ".%s.%s.tmp" % (name, secrets.token_hex(8))
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
try:
    with os.fdopen(fd, "wb") as fh:
        os.fchmod(fd, 0o600)
        fh.write(new)
        fh.flush()
        os.fsync(fd)
    os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
except BaseException:
    try:
        os.unlink(tmp, dir_fd=dfd)
    except OSError:
        pass
    raise
os.fsync(dfd)
say({"none": "saved", "there": "same" if who(old) == who(new) else "changed"}.get(was, was))
'''


def _store(mode: str, account: str, raw: bytes = b"") -> str:
    """_STORE's word for the account's settings folder. For a look: "none",
    "there", "key" (it signs in with an OpenAI key) or "unread" (a login
    file that says no account). For a save: "saved" (there was none
    before), "same", "changed", "key", "unread" or "bad". For both:
    "folder" (it is not a folder of that account's alone) and "keyring"
    (its login is not in a file). '' when it did not run or did not end."""
    import codex_harness
    import codex_login as cl
    python = ["/usr/bin/python3", "-I", "-c", _STORE, mode]
    if account == cl.ASSISTANT:
        cmd = codex_harness._bot_env() + python + [str(codex_harness.BOT_HOME / ".codex")]
    else:
        cmd = python + [str(Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").absolute())]
    r = cl.bounded(cmd + [PROVIDERS["codex"].login_file, str(LOGIN_MAX)], given=raw)
    if r is None:
        return ""
    said = r.stdout.decode("ascii", "replace").strip()
    return said if r.returncode == 0 and re.fullmatch(r"[a-z]{1,10}", said) else ""


# ── what the card offers ─────────────────────────────────────────────

def plan(key: str, can_paste: bool = True) -> dict:
    """What `connect Codex` offers now: {"status": "ok", "accounts": [...],
    "title", "lines"} or {"status": "error", "text"}. The accounts are the
    ones whose sign-in is gone; with none, the assistant's own. Asks each
    account's program, so it takes a second or two. `can_paste`: the chat
    has a place to paste a code; without one a sign-in that needs it has
    only its step at the computer."""
    import codex_confined as cc
    import codex_login as cl
    p = PROVIDERS[key]
    if p.paste:
        return _paste_plan(p, can_paste)
    states = {cl.ASSISTANT: cl.state(cl.ASSISTANT)}
    if cl.owner_used():
        states[cl.OWNER] = cl.state(cl.OWNER)
    broken = [a for a, s in states.items() if s in (cl.SIGNED_OUT, cl.REFUSED)]
    # A container has its image's Codex; available() says what is missing there.
    if (not broken and states[cl.ASSISTANT] == cl.UNKNOWN and not cc.in_image()
            and not cl.program_version(cl.ASSISTANT)):
        return {"status": "error", "text":
                f":information_source: {p.name} is not set up on {_brand.product()}'s computer yet. The "
                "step for it is done there: `bash deploy/enable-codex.sh`. If someone set "
                f"{_brand.product()} up for you, ask them."}
    accounts = broken or [cl.ASSISTANT]
    ok, why = available(key, accounts[0])
    if not ok:
        return {"status": "error", "text": why}
    first = with_key = False
    for a in accounts:
        found = _store("look", a)
        if found not in ("none", "there", "key", "unread"):
            return {"status": "error", "text": ":information_source: " + at_the_computer(key, a)}
        first = first or (found == "none" and a == cl.ASSISTANT)
        with_key = with_key or found == "key"
    return {"status": "ok", "accounts": accounts, "lines": _card_lines(p, accounts, bool(broken), with_key),
            "title": f"Sign in to {p.name}" + ("" if first else " again")}


def _card_lines(p: Provider, accounts: list[str], broken: bool, with_key: bool = False) -> list[str]:
    lines = []
    if len(accounts) > 1:
        lines.append(f"Two {p.name} sign-ins ended: the one that answers you, and the one that sorts your "
                     "mail. You approve them one after the other, each with a code of its own.")
    elif accounts == ["owner"]:
        lines.append(f"This is the {p.name} sign-in that sorts your mail.")
    elif not broken:
        lines.append(f"{p.name} is signed in now. It stays as it is until the new sign-in is complete.")
    if with_key:
        lines.append(f"{p.name} works with an {p.company} key now. After this sign-in it works with the ChatGPT "
                     "account that you sign in to, and no longer with the key.")
    lines.append(f"Tap Sign in to get a link and a code here. Open the link, sign in to {p.company} and type "
                 "the code.")
    return lines


def _claude_states() -> dict:
    """claude_login.state of each Claude account that has work here. The
    owner's counts as signed out while its last run was turned away, which
    `claude auth status` cannot tell."""
    import claude_login as cl
    states = {cl.ASSISTANT: cl.state(cl.ASSISTANT)}
    if cl.owner_used():
        ok, ends = cl.state(cl.OWNER)
        states[cl.OWNER] = (False if cl.owner_refused() else ok, ends)
    return states


def _paste_plan(p: Provider, can_paste: bool) -> dict:
    """The plan of a Claude sign-in: the accounts that are signed out, or
    whose login ends soon; with none, the assistant's own. An account that
    cannot sign in from here gets its step."""
    import claude_login as cl
    states = _claude_states()
    broken = [a for a, (ok, _ends) in states.items() if ok is False]
    accounts = broken or [a for a, (_ok, ends) in states.items() if ends_soon(ends)] or [cl.ASSISTANT]
    here = [a for a in accounts if can_paste and available(p.key, a)[0]]
    sorts = {cl.ASSISTANT: "answers you", cl.OWNER: "sorts your mail"}
    # An account with no sign-in from here keeps its own step.
    left = [f"The Claude that {sorts[a]} needs a sign-in too, and that one is done at the computer: "
            f"`{cl.sign_in_command(a)}`" for a in accounts if a not in (here or accounts[:1])]
    if not here:
        return {"status": "error", "text": " ".join(
            [":information_source: " + at_the_computer(p.key, accounts[0]), *left])}
    lines = []
    if len(here) > 1:
        lines.append("Two sign-ins are needed: for the Claude that answers you, and for the one that sorts your "
                     "mail. You do them one after the other.")
    elif here == [cl.OWNER]:
        lines.append("This is the Claude sign-in that sorts your mail.")
    elif not broken:
        lines.append("Claude is signed in now. It stays as it is until the new sign-in is complete.")
    lines += [f"Tap Sign in to get a link from Claude Code. It opens {p.company}'s own page. Sign in there and copy "
              "the code it gives you.",
              "Then come back here and paste the code. It goes to Claude Code on "
              f"{_brand.product()}'s computer, and {_brand.product()} does not keep it.",
              f"To sign in another way, do it at the computer: `{cl.sign_in_command(here[0])}`", *left]
    return {"status": "ok", "accounts": here, "title": "Sign in to Claude Code", "lines": lines}


def ends_soon(ends: float | None) -> bool:
    return ends is not None and ends - time.time() < SOON_S


# ── one sign-in ──────────────────────────────────────────────────────

class _Ended(Exception):
    """The sign-in ended without a login: `why` is cancelled, expired,
    failed, off, busy, unreached, link, code, silent, turned down or sent.
    `sent`: the program was cut off with the code in its hands, so it may
    have finished."""

    def __init__(self, why: str, sent: bool = False):
        super().__init__(why)
        self.sent = sent


def _program_env(p: Provider, exe: str, home: Path) -> dict[str, str]:
    """What the program gets of this process's environment: how to reach
    the network, and nothing else."""
    keep = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR",
            "NODE_EXTRA_CA_CERTS", "CODEX_CA_CERTIFICATE")
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    return {**env, "HOME": str(home), p.home_var: str(home), "PATH": _search_path(exe),
            "TMPDIR": str(home), "LANG": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1"}


def read_code(p: Provider, said: str, whole: bool = False) -> str | None:
    """The code in what the program printed so far, None while there is
    none. The link and the code each stand alone on a line. Raises
    _Ended("link") when another link than the provider's stands there, and
    _Ended("code") at a code of another form. A link inside a sentence (an
    error, a notice of a new release) is not an offer, and is passed over.
    `whole`: the program ended, so its last line is whole too."""
    lines = _ANSI_RE.sub("", said).split("\n")
    if not whole:
        lines = lines[:-1]
    linked = False
    for line in lines:
        word = line.strip()
        if not word or len(word.split()) > 1:
            continue
        if "://" in word:
            if word != p.link:
                raise _Ended("link")
            linked = True
        elif linked:
            if p.code.fullmatch(word):
                return word
            raise _Ended("code")
    return None


def _why_failed(said: str, coded: bool) -> str:
    """Why the program ended with an error, from what it printed, in one
    word of _Ended."""
    low = said.lower()
    if "not enabled" in low:
        return "off"
    if re.search(r"\b429\b|too many requests|rate limit", low):
        return "busy"
    if coded and re.search(r"timed out after|expired", low):
        return "expired"
    if re.search(r"error sending request|status (?:code )?5\d\d|timed? ?out|connection|network|\bdns\b"
                 r"|could not resolve|\beconn[a-z]+|\b(?:enotfound|eai_again|ehostunreach|enetunreach|epipe)\b", low):
        return "unreached"
    return "failed"


def _kill(proc: subprocess.Popen) -> None:
    """End the program and all it started: it leads its own group, and an
    nvm launcher's real program is in it."""
    for sig, wait in ((signal.SIGTERM, 3), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(wait)
        except subprocess.TimeoutExpired:
            continue
        if sig == signal.SIGTERM:
            time.sleep(0.1)     # what the leader left behind gets the second one


def _sign_in(p: Provider, exe: str, home: Path, on_code, control: int) -> bytes:
    """Run the program in its new folder until it holds a login, and return
    the login file's bytes. `on_code(code, until)` gets the code; `control`
    is the descriptor whose bytes or end cancel it. Raises _Ended."""
    _owner_trust.write_owner_file(home / "config.toml", p.settings)
    proc = subprocess.Popen([exe, *p.args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, cwd=str(home), start_new_session=True,
                            env=_program_env(p, exe, home), umask=0o077)
    said, code, until = "", None, time.time() + CODE_WAIT_S
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ, "out")
            sel.register(control, selectors.EVENT_READ, "control")
            over = False
            while not over:
                left = until - time.time()
                if left <= 0:
                    raise _Ended("expired" if code else "silent")
                for got, _ in sel.select(min(left, 5)):
                    if got.data == "control":
                        raise _Ended("cancelled")
                    chunk = os.read(proc.stdout.fileno(), 4096)
                    over = not chunk
                    said += chunk.decode("utf-8", "replace")
                    if len(said) > OUTPUT_MAX:
                        raise _Ended("failed")
                if code is None and (code := read_code(p, said, whole=over)):
                    until = time.time() + CODE_TTL_S
                    on_code(code, until)
                    until += GRACE_S
        try:
            rc = proc.wait(10)
        except subprocess.TimeoutExpired:
            raise _Ended("failed") from None
        if rc != 0 or code is None:
            raise _Ended(_why_failed(said, code is not None))
        return _new_login(p, exe, home)
    finally:
        _kill(proc)
        proc.stdout.close()


def read_link(said: str) -> str:
    """The first whole word of the program's output that is a link to
    Anthropic's sign-in page, '' while there is none. No other link in it is
    shown to anyone."""
    for word in re.findall(r"\S+(?=\s)", _ANSI_RE.sub("", said)):
        if CLAUDE_LINK_RE.fullmatch(word):
            return word
    return ""


def _turned_down(said: str, sent: bool) -> bool:
    """The program's last words say that Anthropic did not take the code, in
    the forms its releases print."""
    low = said.lower()
    return "code" in low and "accepted" in low or sent and bool(re.search(r"status code 40[013]\b", low))


def _paste_sign_in(account: str, on_ask, on_sent, control: int) -> bool:
    """Run Claude Code's own sign-in as `account` until it says that it is
    done. `on_ask(link, until, again)` gets the link once, and again each time
    the program asks once more, whatever it found wrong with what was pasted;
    `on_sent()` is called before a code goes to
    it. `control` is the descriptor whose lines are the code, and whose end
    cancels: what comes in is written to the program and to nothing else. A
    program that has the code gets FINISH_S to end by itself. Returns whether
    the end came by then. Raises _Ended."""
    import claude_login
    exe = claude_login.program(account)
    if not exe:
        raise _Ended("failed")
    cmd, env = claude_login.runner(account, exe, CODE_WAIT_S + CODE_TTL_S + GRACE_S)
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            cwd="/", start_new_session=True, env=env)
    said, link, asked, last = "", "", False, time.time() + CODE_WAIT_S
    sent = closed = False
    whole, codes = "", 0
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ, "out")
            sel.register(control, selectors.EVENT_READ, "control")
            over, until = False, last
            while not over:
                left = until - time.time()
                if left <= 0:
                    raise _Ended("cancelled" if closed else "silent" if not link else "expired" if asked
                                 else "unreached", sent)
                for got, _ in sel.select(min(left, 5)):
                    if got.data == "control":
                        if not (code := os.read(control, 4096)):
                            if not sent:
                                raise _Ended("cancelled")
                            closed, until = True, min(until, time.time() + FINISH_S)
                            sel.unregister(control)
                        elif asked:
                            on_sent()
                            codes += 1
                            said, asked, sent, until = "", False, True, time.time() + CODE_WAIT_S
                            try:
                                proc.stdin.write(code)
                                proc.stdin.flush()
                            except OSError:
                                pass        # it ended; its output says why
                        del code
                        continue
                    chunk = os.read(proc.stdout.fileno(), 4096)
                    over = not chunk
                    text = chunk.decode("utf-8", "replace")
                    said, whole = said + text, whole + text
                    if len(whole) > OUTPUT_MAX:
                        raise _Ended("failed", sent)
                if not link and (link := read_link(said)):
                    said, asked, last = "", True, time.time() + CODE_TTL_S
                    until = last
                    on_ask(link, last, False)
                elif link and not asked and not over and whole.count(PASTE_PROMPT) > codes:
                    # It asked more often than it got a code: it took none.
                    if closed:
                        raise _Ended("cancelled")
                    said, asked, sent, until = "", True, False, last
                    on_ask(link, last, True)
        try:
            rc = proc.wait(10)
        except subprocess.TimeoutExpired:
            raise _Ended("failed", sent) from None
        if rc != 0 or not link:
            # 1 is the program's own word that it did not sign in. Any other
            # end was not its own.
            raise _Ended("turned down" if _turned_down(said, sent) else _why_failed(said, False), sent and rc != 1)
        return closed
    finally:
        # The end of its stdin ends the program and all it started, also
        # where it runs as another account and takes no signal from here.
        for pipe in (proc.stdin, proc.stdout):
            try:
                pipe.close()
            except OSError:
                pass
        try:
            proc.wait(12)
        except subprocess.TimeoutExpired:
            _kill(proc)


def _landed(was: dict, now: dict) -> bool | None:
    """Whether a new Claude login is in place after the program was cut off
    with the code: `was` and `now` are what it says of the login before and
    after. None when they do not tell."""
    if not now:
        return None
    if not now["loggedIn"]:
        return False
    if was.get("loggedIn") is False:
        return True
    if not was:
        return None
    ends = [x.get("loginExpiresAt") for x in (was, now)]
    if ends[0] != ends[1] or was.get("email") != now.get("email"):
        return True
    return False if ends[0] else None


def _paste_run(account: str, was: dict, on_ask, on_sent, control: int) -> str:
    """_paste_sign_in, and what is true after a program that was cut off with
    the code: a login that it had finished by then stands. Returns what to
    say of that, '' for a sign-in that ran to its end. Raises _Ended."""
    import claude_login
    try:
        if not _paste_sign_in(account, on_ask, on_sent, control):
            return ""
    except _Ended as e:
        landed = _landed(was, claude_login.status(account)) if e.sent else False
        if landed is None:
            raise _Ended("sent") from None
        if not landed:
            raise
    return " The code was already sent when this stopped, so the sign-in is complete."


def _settle(p: Provider, account: str, was: dict) -> tuple[str, str]:
    """The new Claude login of `account`, tried once (claude_login.settle).
    Returns _account_line's word for the account that is in place, and what
    to say besides. `was`: what the program said of the login before."""
    import claude_login
    now = claude_login.status(account)
    proof, token = claude_login.settle(account) if now.get("loggedIn") is not False else ("refused", "")
    if proof == "refused":
        raise Refused(f":x: The new sign-in is in place, but {p.company} does not take it. "
                      + at_the_computer(p.key, account), "not taken")
    out = f"take out the line `{claude_login.TOKEN_VAR}` in {claude_login.token_place(account)}"
    if token == "stuck":
        # The new login is behind it, so nothing is recorded as signed in.
        raise Refused(f":x: The new sign-in is in place, but Claude Code still uses an older sign-in token first, "
                      f"and {p.company} refuses that one. I could not remove it. At the computer, {out}. If someone "
                      f"set {_brand.product()} up for you, ask them.", "old token stays")
    _record(p.key, account)
    if account == claude_login.OWNER and token != "kept":
        # The refused run was on the login that this one replaces. The next
        # run that is turned away says it again.
        claude_login.note_owner("")
    more = {"gone": f" I removed an old sign-in token that {p.company} refuses.",
            "works": " An older token on the computer still works, and Claude Code uses it first."}.get(token, "")
    if not proof:
        more += " I could not try the new sign-in yet."
    if token == "kept":
        more += (" There may be an older sign-in token on the computer that Claude Code uses first, and I could not "
                 f"try that one. If your next message gets no answer, {out} at the computer.")
    elif not proof:
        more += f" If your next message gets no answer, say `{words(p.key)}` again."
    old, new = was.get("email"), now.get("email")
    if old and new:
        return "same" if old == new else "changed", more
    return "first" if was.get("loggedIn") is False else "unread", more


def _new_login(p: Provider, exe: str, home: Path) -> bytes:
    """The finished login of the new folder, checked to be whole and to be
    one that the program itself takes."""
    import codex_login as cl
    try:
        raw = _owner_trust.read_owner_file(home / p.login_file)
        tokens = json.loads(raw)["tokens"]
        whole = len(raw) <= LOGIN_MAX and all(
            isinstance(tokens.get(k), str) and tokens[k] for k in ("id_token", "access_token", "refresh_token"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, _owner_trust.OwnerTrustError):
        whole = False
    r = cl.bounded([exe, "login", "status"], env=_program_env(p, exe, home), text=True) if whole else None
    if r is None or "not logged in" in f"{r.stdout}\n{r.stderr}".lower():
        raise _Ended("failed")
    return raw


def cut_off_text(key: str, sent: bool = False) -> str:
    if sent:
        return f":warning: {_brand.product()} restarted while this sign-in ran. {_maybe(PROVIDERS[key])}"
    return f":x: {_brand.product()} restarted, so this sign-in stopped. Say `{words(key)}` for a new card."


def _maybe(p: Provider) -> str:
    """What to do when nobody can say how a sign-in ended."""
    return (f"The code was already sent, so {p.name} may be signed in now. Look in Settings, under Models. If it "
            f"says signed out, or a message gets no answer, say `{words(p.key)}` again.")


def _ended_text(p: Provider, why: str) -> str:
    again = f"Say `{words(p.key)}` for a new card."
    if why == "sent":
        return f":warning: The sign-in stopped before I could see its end. {_maybe(p)}"
    if p.paste and why in ("expired", "silent", "turned down"):
        return {"expired": f":hourglass: The time for this sign-in is up. {again}",
                "silent": f":x: Claude Code gave no answer in time. {again}",
                "turned down": f":x: {p.company} did not take that code. Each code works once, for a few minutes. "
                               f"{again}"}[why]
    return {
        "cancelled": ":no_entry_sign: The sign-in was cancelled.",
        "expired": f":hourglass: The code's time is up. {again}",
        "off": f":x: {p.company} gives no codes to this account now. {p.help}",
        "link": f":x: {p.name} gave a link I do not know, so I stopped the sign-in. {again}",
        "code": f":x: {p.name} gave a code I do not know, so I stopped the sign-in. {again}",
        "silent": f":x: {p.name} gave no code in time. {again}",
        "busy": f":x: {p.company} gives no more codes for the moment. Wait a few minutes, then say "
                f"`{words(p.key)}` for a new card.",
        "unreached": f":x: {p.company} did not answer. Wait a few minutes, then say `{words(p.key)}` for a new "
                     "card.",
    }.get(why, f":x: The {p.name} sign-in did not finish. {again}")


def _new_folder() -> Path:
    d = _dir() / f"try-{secrets.token_hex(8)}"
    d.mkdir(mode=0o700)
    return d


def remove_old_folders() -> int:
    """Remove what a sign-in that was cut off left behind; how many. For
    the bot's start, when none runs."""
    gone = 0
    try:
        for d in _base().glob("try-*"):
            shutil.rmtree(d, ignore_errors=True)
            gone += 1
    except OSError:
        pass
    return gone


def _record(key: str, account: str) -> None:
    def change(old: str) -> str:
        try:
            doc = json.loads(old or "{}")
        except ValueError:
            doc = {}
        doc = doc if isinstance(doc, dict) else {}
        doc[f"{key}:{account}"] = time.time()
        return json.dumps(doc, indent=1, sort_keys=True)
    _owner_trust.update_owner_file(_dir() / SIGNED_IN_FILE, change)


def signed_in_at(private: Path | None, key: str, account: str) -> float | None:
    """When a sign-in from the chat last put `account`'s login in place;
    None for never. For the status light, which the sentinel's next run
    would otherwise tell."""
    at = _read_json(_base(private) / SIGNED_IN_FILE).get(f"{key}:{account}")
    return float(at) if isinstance(at, (int, float)) else None


def _consume(token: str, nonce: str) -> None:
    import graph_actions
    if not graph_actions._validate_and_consume_token(token, TOKEN_ACTION, nonce):
        raise Refused(":x: That tap was not confirmed, so no sign-in started.", "no token")


def _put(p: Provider, account: str, raw: bytes) -> str:
    """The new login into `account`'s settings folder; _STORE's word for
    what was there before."""
    import codex_login as cl
    said = _store("save", account, raw)
    if said not in ("saved", "same", "changed", "key", "unread"):
        raise Refused(f":x: The new {p.name} sign-in could not be saved, and the one before is as it was. "
                      + at_the_computer(p.key, account), f"not saved ({said or 'no answer'})")
    if cl.says_signed_in(account) is False:
        raise Refused(f":x: The new {p.name} sign-in is in place, but {p.name} does not take it. "
                      + at_the_computer(p.key, account), "not taken")
    _record(p.key, account)
    return said


def _unmark(key: str) -> None:
    """A record that says the model is not used here goes: the owner just
    signed in to it, so the computer answers for it."""
    try:
        import model_routing
        if model_routing.set_up_marks().get(key) is False:
            model_routing.mark_set_up(key, None)
    except Exception as e:  # noqa: BLE001 - the sign-in stands
        print(f"hosted_signin: the set-up record stays: {type(e).__name__}", file=sys.stderr)


def _account_line(p: Provider, before: list[str]) -> str:
    """What the owner must know of the account that is in place now: that it
    is another one than before, or that this could not be seen. `before`:
    _STORE's word for each login that was saved."""
    if "changed" in before:
        return (f"\n:warning: This is a different {p.company} account from the one before. If you did not mean "
                f"that, say `{words(p.key)}` and sign in to the other one.")
    if "key" in before:
        return (f"\n:warning: {p.name} worked with an {p.company} key before. Now it works with the ChatGPT "
                "account that you signed in to.")
    if "unread" in before:
        return ("\n:warning: I could not read the sign-in from before, so I cannot say whether this is the same "
                f"{p.company} account.")
    if "first" in before:
        return (f"\nThere was no sign-in here before, so I cannot compare the {p.company} account. If it is not "
                f"the one you meant, say `{words(p.key)}` and sign in to the other one.")
    return ""


def _joined(notes: list[tuple[str, str]], of: int) -> str:
    """What to say of each account besides, each thing once: `notes` has
    (account, words). On a card for two (`of`) it says which one is meant."""
    said = [(a, text) for a, text in notes if text]
    if of < 2:
        return "".join(text for _a, text in said)
    if len(said) == 2 and said[0][1] == said[1][1]:
        return " For both:" + said[0][1]
    return "".join({"assistant": " For the one that answers you:", "owner": " For the one that sorts your mail:"}[a]
                   + text for a, text in said)


def done_text(p: Provider, before: list[str], more: str = "") -> str:
    return (f":white_check_mark: {p.name} is signed in. If a message got no answer, tap Try again under it, or "
            "send it once more." + more + _account_line(p, before))


def run(request: dict, control: int, emit) -> dict:
    """The tapped card's sign-in, start to end; the last line's fields.
    `emit` gets the line of each code, or of each link that waits for one."""
    _require_owner()
    nonce = str(request.get("nonce") or "")
    _consume(str(request.get("token") or ""), nonce)
    got, row = _move(nonce, "claimed", "begun")
    p = PROVIDERS.get(str(row.get("provider") or ""))
    accounts = [a for a in row.get("accounts") or [] if a in ("assistant", "owner")]
    if got != "ok" or p is None or not accounts:
        raise Refused(":x: I have no record of this card, so no sign-in started.", "no card")
    first = _container_first(p)
    if first:
        raise Refused(first, "the container is not ready")
    exe = "" if p.paste else trusted_program(p.key)
    if not (exe or p.paste and all(available(p.key, a)[0] for a in accounts)):
        raise Refused(":information_source: " + at_the_computer(p.key), "no trusted program")
    audit("started", provider=p.key, accounts=accounts)
    before: list[str] = []
    notes: list[tuple[str, str]] = []
    late = ""

    def ask(n: int, link: str, until: float, again: bool) -> None:
        if again:       # the program took no code, so a cut-off has none to tell of
            _move(nonce, "begun", "begun", sent=False)
        emit({"status": "ask", "n": n, "of": len(accounts), "link": link, "until": until, "again": again})
    for n, account in enumerate(accounts, 1):
        home = None if p.paste else _new_folder()
        try:
            if p.paste:
                import claude_login
                was = claude_login.status(account)
                late = _paste_run(account, was, functools.partial(ask, n),
                                  lambda: _move(nonce, "begun", "begun", sent=True), control) or late
                word, said = _settle(p, account, was)
                before.append(word)
                notes.append((account, said))
            else:
                raw = _sign_in(p, exe, home, lambda code, until, n=n: emit(
                    {"status": "code", "n": n, "of": len(accounts), "link": p.link, "code": code, "until": until}),
                    control)
                before.append(_put(p, account, raw))
        except (_Ended, Refused) as e:
            why = e.why if isinstance(e, Refused) else str(e)
            audit("ended", provider=p.key, account=account, why=why)
            text = e.text if isinstance(e, Refused) else _ended_text(p, why)
            if n > 1:
                text += " The first of the two sign-ins worked, so only the second is left."
                text += _joined(notes, len(accounts)) + _account_line(p, before)
            return {"status": "ended", "why": why, "text": text, "saved": n - 1}
        finally:
            if home:
                shutil.rmtree(home, ignore_errors=True)
        audit("signed in", provider=p.key, account=account,
              account_changed={"saved": False, "same": False, "changed": True}.get(before[-1], before[-1]))
        emit({"status": "saved", "n": n, "of": len(accounts)})
    _unmark(p.key)
    return {"status": "ok", "text": done_text(p, before, late + _joined(notes, len(accounts))), "saved": len(accounts)}


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv != ["run"]:
        print(__doc__)
        return 2

    def emit(line: dict) -> None:
        try:
            print(json.dumps(line), flush=True)
        except BrokenPipeError:
            pass        # the bot is gone; the end of stdin stops this too

    def stop(*_):
        raise SystemExit(143)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    fd, line = sys.stdin.fileno(), b""
    while not line.endswith(b"\n") and len(line) < 8192:
        got = os.read(fd, 1)    # one byte at a time: what follows the line is Cancel
        if not got:
            break
        line += got
    try:
        request = json.loads(line)
        out = run(request if isinstance(request, dict) else {}, fd, emit)
    except Refused as e:
        audit("refused", why=e.why)
        out = {"status": "ended", "why": e.why, "text": e.text, "saved": 0}
    except Exception as e:  # noqa: BLE001 - the error's own text is no chat line
        audit("failed", why=type(e).__name__)
        out = {"status": "ended", "why": type(e).__name__, "saved": 0,
               "text": ":x: The sign-in failed on this computer. Try again in a minute."}
    emit(out)
    return 0 if out["status"] == "ok" else 1


# ── the live sign-in, in the bot ─────────────────────────────────────

class Live:
    """The one sign-in that runs, held in the bot's memory: the card it is
    on, and the link and the code while they work. A code that the owner
    pastes is passed on (`give`) and not held. Nothing here is written
    anywhere. A sign-in that hangs is ended, so its place comes free."""
    LOOK_S = 1      # how often the clock of the child is looked at
    STOP_S = 15     # what the child gets to clean up, before a kill

    def __init__(self, spawn=None):
        self._spawn = spawn or self._start
        self._lock = threading.Lock()
        self._now: dict | None = None
        self._proc = None
        self._end = 0.0

    @staticmethod
    def _start():
        # A session of its own, so a signal to the bot's group reaches it
        # through the end of its stdin and it can clean up.
        return subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "run"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1,
                                cwd=str(Path(__file__).resolve().parents[1]), start_new_session=True)

    def take(self, key: str, nonce: str, channel: str, msg_id: str) -> bool:
        """Hold the place for this card's sign-in; False while another runs."""
        with self._lock:
            if self._now is not None:
                return False
            self._now = {"provider": key, "nonce": nonce, "channel": channel, "id": msg_id, "code": ""}
            return True

    def _watch(self, proc, over: threading.Event) -> None:
        """End the child `proc` when its time is up before it is `over`. A
        SIGTERM lets it end its own program and remove its folder."""
        while not over.wait(self.LOOK_S):
            with self._lock:
                late = time.time() >= self._end
            if late:
                audit("ended", why="hung")
                proc.terminate()
                if not over.wait(self.STOP_S):
                    proc.kill()
                return

    def run(self, token: str, on_code, on_saved=None) -> dict:
        """Run the held sign-in to its end; its last line, {} when it gave
        none in its time. `on_code(line)` is called for each code, once it
        can be read here."""
        out: dict = {}
        over = threading.Event()
        cancelled = {"status": "ended", "why": "cancelled", "text": ":no_entry_sign: The sign-in was cancelled."}
        try:
            with self._lock:
                now = self._now
                if now is None or now.get("cancelled"):
                    return cancelled
                proc = self._proc = self._spawn()
                self._end = time.time() + CODE_WAIT_S + AROUND_S
                threading.Thread(target=self._watch, args=(proc, over), daemon=True).start()
                proc.stdin.write(json.dumps({"token": token, "nonce": now["nonce"]}) + "\n")
                proc.stdin.flush()
            for line in proc.stdout:
                try:
                    out = json.loads(line)
                except ValueError:
                    continue
                if out.get("status") in ("code", "ask"):
                    with self._lock:
                        if now.get("cancelled"):
                            continue
                        now.update({k: out.get(k) for k in ("n", "of", "link", "until")}, code=out.get("code") or "",
                                   again=bool(out.get("again")), sent=False,
                                   ask=secrets.token_urlsafe(12) if out["status"] == "ask" else "")
                        self._end = float(out["until"]) + GRACE_S + AROUND_S
                    on_code(out)
                elif out.get("status") == "saved":
                    with self._lock:
                        now.update(code="", link="", ask="", sent=False)
                        if not now.get("cancelled"):
                            self._end = time.time() + CODE_WAIT_S + AROUND_S
                    if on_saved is not None:
                        on_saved(out)
            try:
                proc.wait(20)
            except subprocess.TimeoutExpired:
                pass
        finally:
            over.set()
            with self._lock:
                proc = self._proc
            if proc is not None and proc.poll() is None:
                # The end of its stdin makes it stop the program it runs; a
                # kill alone would leave that one behind.
                try:
                    proc.stdin.close()
                    proc.wait(15)
                except (OSError, subprocess.TimeoutExpired):
                    proc.kill()
            if proc is not None and out.get("status") not in ("ok", "ended"):
                remove_old_folders()    # it could not do that itself
            with self._lock:
                ended, self._now, self._proc = self._now, None, None
        if out.get("status") in ("ok", "ended"):
            return out
        if ended and ended.get("sent"):
            return {"status": "ended", "why": "sent", "text": _ended_text(PROVIDERS[ended["provider"]], "sent")}
        return cancelled if ended and ended.get("cancelled") else {}

    def cancel(self, nonce: str) -> bool:
        """End the sign-in of this card; True when it was the one that ran.
        One whose code was sent may be complete: the child looks, and its
        last line says what is there."""
        with self._lock:
            if self._now is None or self._now["nonce"] != nonce:
                return False
            sent = self._now.get("sent")
            self._now.update(cancelled=True, code="", link="", ask="")
            if not sent:        # else the child gets the time to look
                self._end = min(self._end, time.time() + CANCEL_S)
            if self._proc is not None:
                try:
                    self._proc.stdin.close()
                except OSError:
                    pass
            return True

    def give(self, channel: str, msg_id: str, ask: str, code: str) -> None:
        """The code that the owner pasted, to the program that asked for it
        and to nothing else. `ask` names the one question it answers, so a
        code goes in once. ValueError when nothing here waits for it."""
        with self._lock:
            now = self._now
            if now is None or self._proc is None or now.get("cancelled") or not now.get("ask") \
                    or (now["channel"], now["id"]) != (channel, msg_id) \
                    or not secrets.compare_digest(now["ask"].encode(), ask.encode("utf-8", "replace")):
                raise ValueError("This card does not wait for a code now.")
            now.update(ask="", again=False, sent=True)
            self._end = time.time() + CODE_WAIT_S + PROVE_S
            try:
                self._proc.stdin.write(code + "\n")
                self._proc.stdin.flush()
            except (OSError, ValueError):
                raise ValueError("The sign-in ended before the code arrived. Ask for a new card.") from None

    def give_up(self, nonce: str) -> None:
        """Leave the place `take` held, for a sign-in that never ran."""
        with self._lock:
            if self._now is not None and self._now["nonce"] == nonce and self._proc is None:
                self._now = None

    def running(self) -> dict | None:
        """The card of the sign-in that runs, without its link or code."""
        with self._lock:
            return {k: self._now[k] for k in ("provider", "channel", "id")} if self._now else None

    def shown(self) -> dict:
        """What the card shows now; {} with none. The time of a link that
        waits for a code says nothing once the code is sent."""
        with self._lock:
            now = dict(self._now or {})
        if not now.get("link") or not now.get("sent") and time.time() >= float(now.get("until") or 0):
            return {}
        p = PROVIDERS[now["provider"]]
        if p.paste:
            return {**{k: now[k] for k in ("channel", "id", "n", "of", "link", "until", "ask", "again")},
                    "paste": True, "name": "Claude Code", "company": p.company}
        return {**{k: now[k] for k in ("channel", "id", "n", "of", "link", "code", "until")},
                "name": p.name, "company": p.company, "help": p.help}


LIVE = Live()


# ── the web app's Settings ───────────────────────────────────────────

class LiveSettings:
    """`/api/settings/signin-live`: the link and the code of the sign-in
    that runs, for the owner's own app to draw on its card, and the way in
    for a code that the owner pastes there. `acts`: the web front end takes
    both only from a request that may press a card's buttons."""
    acts = True

    def __init__(self, live: Live | None = None):
        self.live = live or LIVE

    def get(self) -> dict:
        return {"signin": self.live.shown() or None}

    def save(self, body: dict) -> dict:
        """Pass the pasted code on. No error here holds any of it."""
        code = body.pop("code", None)
        if not isinstance(code, str) or not code.strip():
            raise ValueError("Paste the code first.")
        code = code.strip()
        if not PROVIDERS["claude"].code.fullmatch(code):
            raise ValueError("That is not a code from Anthropic's page. Copy the code there and paste it here.")
        self.live.give(*(str(body.get(k) or "") for k in ("channel", "id", "ask")), code)
        return self.get()


class SignInSettings:
    """`/api/settings/signin`: the AI services set up here, which one does
    the work, and whether each is signed in. A service that is not set up
    has no row."""
    KEEP_S = 30

    def __init__(self):
        self._lock = threading.Lock()
        self._rows, self._at = None, 0.0

    def forget(self) -> None:
        with self._lock:
            self._rows = None

    def get(self) -> dict:
        with self._lock:
            if self._rows is None or time.time() - self._at > self.KEEP_S:
                self._rows, self._at = self._look(), time.time()
            return {"models": [dict(r) for r in self._rows]}

    def save(self, body: dict) -> dict:
        raise ValueError("Tap Sign in to get a card.")

    @staticmethod
    def _look() -> list[dict]:
        import model_routing as mr
        try:
            here = [k for k in mr.REGISTRY if k in {*mr.set_up(), *mr.watched()}]
            works = mr.hosted_default()
        except Exception as e:  # noqa: BLE001 - the page says that it cannot tell
            print(f"hosted_signin: the models set up here are not known: {type(e).__name__}", file=sys.stderr)
            return []
        return [{"model": k, "name": mr.MODEL_NAMES[k], "works": k == works,
                 **_ROWS.get(mr.REGISTRY[k]["harness"], _unknown_row)()} for k in here]


# The page the bot serves; a finished sign-in makes it look again (forget).
SIGN_IN_PAGE = SignInSettings()


def _codex_row() -> dict:
    import codex_login as cl
    states = [cl.state(cl.ASSISTANT)] + ([cl.state(cl.OWNER)] if cl.owner_used() else [])
    bad = [s in (cl.SIGNED_OUT, cl.REFUSED) for s in states]
    if not any(bad):
        if cl.owner_turned_away():
            return _owner_row(cl)
        known = cl.UNKNOWN not in states
        return {"ok": True if known else None, "words": "Signed in." if known else "I could not check the sign-in."}
    ok, _why = available("codex")
    said = "Signed out." if bad[0] else "Signed out for sorting your mail."
    if ok:
        return {"ok": False, "words": said, "action": {"label": "Sign in again", "say": words("codex")}}
    first = _container_first(PROVIDERS["codex"])
    if first:
        return {"ok": False, "words": f"{said} {first.split(': ', 1)[1]}"}
    account = cl.ASSISTANT if bad[0] else cl.OWNER
    return {"ok": False, "words": said + " Sign in again at the computer:", "step": cl.sign_in_command(account)}


# What ends the record of a run that was turned away, for a person who has
# signed in at the computer since.
_ONCE_SORTED = " After you sign in, this changes once mail is sorted again."


def _owner_row(login) -> dict:
    """The row in a container that does not have the owner's own sign-in
    (`login`: codex_login or claude_login), once a run that sorts the mail
    was turned away. No card can make that sign-in, so the row has the
    command and no button for it."""
    return {"ok": False, "words": f"Signed out for sorting your mail.{_ONCE_SORTED} Sign in at the computer:",
            "step": login.sign_in_command(login.OWNER)}


def _claude_row() -> dict:
    """Claude's row. The end of a sign-in comes from the program's own word
    for it (`claude auth status`), and no model runs for it."""
    import claude_login as cl
    states = _claude_states()
    bad = [a for a, (ok, _ends) in states.items() if ok is False]
    soon = [a for a, (_ok, ends) in states.items() if ends_soon(ends)]
    if not bad and cl.owner_turned_away():
        row = _owner_row(cl)
        if soon:
            said = f"The assistant's sign-in ends about {_day(min(states[a][1] for a in soon))}"
            if any(available("claude", a)[0] for a in soon):
                said += ", and the button renews that one"
                row["action"] = {"label": "Sign in again", "say": words("claude")}
            row["words"] = f"{said}. {row['words']}"
        return row
    if not (bad or soon):
        known = all(ok for ok, _ends in states.values())
        return {"ok": True if known else None, "words": "Signed in." if known else "I could not check the sign-in."}
    if bad == [cl.OWNER] and cl.no_sign_in_sorts():
        other = "pick Codex below, or " if _other_ready("codex", "claude") else ""
        return {"ok": False, "words": "Claude cannot sort your mail on a Mac: a scheduled job cannot open its sign-in. "
                                      f"To end this, {other}turn mail sorting off at the computer:",
                "step": cl.SORTING_STEP}
    if bad:
        said = "Signed out." if cl.ASSISTANT in bad else "Signed out for sorting your mail."
        if bad == [cl.OWNER] and cl.owner_refused():
            said += _ONCE_SORTED
    else:
        said = f"Signed in, but this ends about {_day(min(states[a][1] for a in soon))}."
    if _other_ready("codex", "claude"):
        said += " Codex is set up here too: pick it below to use it now."
    if any(available("claude", a)[0] for a in bad or soon):
        return {"ok": False, "words": said, "action": {"label": "Sign in again", "say": words("claude")}}
    return {"ok": False, "words": said + " Sign in again at the computer:",
            "step": cl.sign_in_command((bad or soon)[0])}


def _other_ready(other: str, works: str) -> bool:
    """`other` is set up here while `works` does the work, so the owner can
    change to it on the same page."""
    try:
        import model_routing as mr
        return other in mr.set_up() and mr.default_model() == works
    except Exception:  # noqa: BLE001 - what is not known is not offered
        return False


def _day(at: float) -> str:
    d = datetime.fromtimestamp(at)
    return f"{d.day} {d:%B}"


def _antigravity_row() -> dict:
    """Antigravity's row, from what its last run said; no run starts for it."""
    import antigravity_login as al
    if (found := al.state()) == al.SIGNED_OUT:
        return {"ok": False, "words": "Its last answer said it was signed out. This changes after its next answer. "
                                      "Sign in again at the computer:", "step": al.sign_in_command()}
    if found == al.SIGNED_IN:
        return {"ok": True, "words": "Signed in."}
    return {"ok": None, "words": "Not known yet. I can tell after its next answer."}


def _unknown_row() -> dict:
    return {"ok": None, "words": "I cannot check the sign-in of this one."}


# Each program that runs a model has one sign-in, so its row is by the
# program. One with no row here gets no other program's state.
_ROWS = {"codex": _codex_row, "claude": _claude_row, "antigravity": _antigravity_row}


if __name__ == "__main__":
    raise SystemExit(main())
