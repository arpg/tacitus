#!/usr/bin/env python3
"""Sign in to a hosted model again from the chat (docs/security-model.md,
"AI sign-in from the chat"). Codex is the one provider with a sign-in here;
PROVIDERS holds what differs between two.

A Codex sign-in is a device code: the owner's Codex asks OpenAI for a link
and a code, the owner opens the link on any device, signs in and types the
code there, and OpenAI then hands the login to the program that asked. The
approval goes to whoever made the code. So the link and the code that the
owner reads on a card come from this module alone, and it takes them only
from a program that the assistant's account cannot change:

  - the program is the owner's own Codex (hosted_text.owner_binary), or the
    root-owned one of a container, on a path that no other account can lead
    elsewhere (owner_trust.held_path). On a Mac it is the one that the
    setup step checked (hosted_text.owner_checked). An install with no such
    program signs in at the computer, and the reply names that step;
  - it runs with a settings folder of its own, made new for this one
    sign-in in the owner-private directory. `codex login` ends the login of
    the folder it runs in before it asks for a new one, so the working
    login is never in that folder;
  - only the provider's exact link and a code of its exact form go on a
    card. Any other link, or another form of code, ends the sign-in.

The finished login goes into the settings folder of the account that needs
it: the assistant's as the assistant's account, the owner's as the owner.
It is written to a new file beside the old one and renamed onto it, with no
link followed, so the old login stands until the new one is whole.

What starts one: the owner's own tap on the card's button, with a one-time
token bound to that card (graph_actions.py request-confirm), like the
Outlook sign-in (outlook_signin.py). One sign-in runs at a time. `run` is
the bot's child, and the end of its stdin (Cancel, or a bot that stopped)
ends the program and removes its folder.

The link and the code are kept in the bot's memory while they work and in
no file, log or notification; the program's own output is in none either.
The audit log (`hosted-signin.log` in the owner's log folder) has the time,
the step and whether the account changed.

    python3 preprocessor/hosted_signin.py run    the request on stdin:
        {"token": ..., "nonce": ...}; prints one JSON object a line
"""
from __future__ import annotations

import json
import os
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
_LINK_RE = re.compile(r"\S*://\S*")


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
             "Settings, Security, and start again."),
}

# "connect Codex", "reconnect Codex", "sign in to Codex again".
COMMAND_RE = re.compile(
    r"^\s*(?:(?:re)?connect\s+(?:my\s+)?|sign\s+in\s+(?:to\s+)?(?:my\s+)?)"
    r"(?P<name>" + "|".join(re.escape(p.name) for p in PROVIDERS.values()) + r")"
    r"(?:\s+again)?\s*[.!]?\s*$", re.I)


class Refused(Exception):
    """A step that cannot go on; `text` is the chat line."""

    def __init__(self, text: str, why: str = "refused"):
        super().__init__(why)
        self.text, self.why = text, why


def parse_command(text: str) -> str:
    """The provider that `text` asks to sign in to ("connect Codex"), or ''."""
    m = COMMAND_RE.match(text or "")
    return m.group("name").lower() if m else ""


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


def new_card(key: str, accounts: list[str]) -> str:
    """A nonce for one new card, recorded live with what its tap signs in.
    Never starts with '-', so no command line reads it as a flag."""
    nonce = secrets.token_urlsafe(18)
    while not _NONCE_RE.fullmatch(nonce):
        nonce = secrets.token_urlsafe(18)
    _cards_update(lambda cards, now: cards.__setitem__(
        nonce, {"state": "live", "at": now, "provider": key, "accounts": list(accounts)}))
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


def end_card(nonce: str) -> None:
    """The tapped card's sign-in is over, however it ended."""
    def fn(cards, now):
        if cards.get(nonce, {}).get("state") in ("claimed", "begun"):
            cards[nonce].update(state="ended", changed=now)
    _cards_update(fn)


def cut_off_cards() -> list[dict]:
    """For the bot's start, when no sign-in runs: the cards whose sign-in a
    stop of the bot cut off, each {"provider", "channel", "id"}, and what
    those left behind removed."""
    out: list[dict] = []

    def fn(cards, now):
        for row in cards.values():
            if row.get("state") in ("claimed", "begun"):
                row.update(state="ended", changed=now)
                if row.get("channel") and row.get("id") and row.get("provider") in PROVIDERS:
                    out.append({k: row[k] for k in ("provider", "channel", "id")})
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
    """PATH for the program: its own folder (an nvm install's codex is a
    node script and node is beside it), then the system's."""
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


def trusted_program(key: str) -> str:
    """The program whose link and code the owner can trust, or '' when this
    computer has none that the assistant's account cannot change."""
    import hosted_text
    exe = {"codex": hosted_text.owner_binary}[key]()
    if not exe or _owner_trust.inside_roots(exe, _owner_trust.resident_roots()):
        return ""
    if sys.platform == "darwin":
        # Homebrew's folder belongs to a group, so the path alone says
        # nothing there: the setup step's record of the file does.
        return exe if hosted_text.owner_checked(exe) else ""
    if not _only_ours(exe):
        return ""
    try:
        with open(exe, "rb") as fh:
            script = fh.read(2) == b"#!"
    except OSError:
        return ""
    if script:
        node = shutil.which("node", path=_search_path(exe))
        if not node or not _only_ours(node):
            return ""
    return exe


def at_the_computer(key: str, account: str = "") -> str:
    """The step on the computer, where the chat has no sign-in to offer."""
    import codex_login as cl
    return (f"On this computer, the {PROVIDERS[key].name} sign-in is done at the computer: "
            f"`{cl.sign_in_command(account or cl.ASSISTANT)}`. It shows a link and a code. If someone "
            f"set {_brand.product()} up for you, ask them.")


def available(key: str) -> tuple[bool, str]:
    """Whether the sign-in works from the chat here, and what to do when it
    does not. Asks no program anything."""
    if key not in PROVIDERS:
        return False, ":x: I have no sign-in for that."
    try:
        if _owner_trust.is_owner_process() and trusted_program(key):
            return True, ""
    except Exception as e:  # noqa: BLE001 - what cannot be checked is not used
        print(f"hosted_signin: the program was not checked: {type(e).__name__}", file=sys.stderr)
    return False, ":information_source: " + at_the_computer(key)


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
old = read(dfd, name)
if mode == "look":
    say("there" if who(old) else "none")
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
say("saved" if not who(old) else "same" if who(old) == who(new) else "changed")
'''


def _store(mode: str, account: str, raw: bytes = b"") -> str:
    """_STORE's word for the account's settings folder: "none", "there",
    "folder" (it is not a folder of that account's alone), "keyring" (its
    login is not in a file), "bad", "saved", "same" or "changed"; '' when
    it did not run."""
    import codex_harness
    import codex_login as cl
    python = ["/usr/bin/python3", "-I", "-c", _STORE, mode]
    if account == cl.ASSISTANT:
        cmd = codex_harness._bot_env() + python + [str(codex_harness.BOT_HOME / ".codex")]
    else:
        cmd = python + [str(Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").absolute())]
    try:
        r = subprocess.run(cmd + [PROVIDERS["codex"].login_file, str(LOGIN_MAX)], input=raw,
                           capture_output=True, timeout=30, cwd="/")
    except (OSError, subprocess.SubprocessError):
        return ""
    said = r.stdout.decode("ascii", "replace").strip()
    return said if r.returncode == 0 and re.fullmatch(r"[a-z]{1,10}", said) else ""


# ── what the card offers ─────────────────────────────────────────────

def plan(key: str) -> dict:
    """What `connect Codex` offers now: {"status": "ok", "accounts": [...],
    "title", "lines"} or {"status": "error", "text"}. The accounts are the
    ones whose sign-in is gone; with none, the assistant's own. Asks each
    account's program, so it takes a second or two."""
    import codex_login as cl
    p = PROVIDERS[key]
    ok, why = available(key)
    if not ok:
        return {"status": "error", "text": why}
    states = {cl.ASSISTANT: cl.state(cl.ASSISTANT)}
    if cl.owner_used():
        states[cl.OWNER] = cl.state(cl.OWNER)
    if states[cl.ASSISTANT] == cl.UNKNOWN and not cl.program_version(cl.ASSISTANT):
        return {"status": "error", "text":
                f":information_source: {p.name} is not set up on {_brand.product()}'s computer yet. The "
                "step for it is done there: `bash deploy/enable-codex.sh`. If someone set "
                f"{_brand.product()} up for you, ask them."}
    broken = [a for a, s in states.items() if s in (cl.SIGNED_OUT, cl.REFUSED)]
    accounts = broken or [cl.ASSISTANT]
    first = False
    for a in accounts:
        found = _store("look", a)
        if found not in ("none", "there"):
            return {"status": "error", "text": ":information_source: " + at_the_computer(key, a)}
        first = first or (found == "none" and a == cl.ASSISTANT)
    return {"status": "ok", "accounts": accounts, "lines": _card_lines(p, accounts, bool(broken)),
            "title": f"Sign in to {p.name}" + ("" if first else " again")}


def _card_lines(p: Provider, accounts: list[str], broken: bool) -> list[str]:
    lines = []
    if len(accounts) > 1:
        lines.append(f"Two {p.name} sign-ins ended: the one that answers you, and the one that sorts your "
                     "mail. You approve them one after the other, each with a code of its own.")
    elif accounts == ["owner"]:
        lines.append(f"This is the {p.name} sign-in that sorts your mail.")
    elif not broken:
        lines.append(f"{p.name} is signed in now. It stays as it is until the new sign-in is complete.")
    lines.append(f"Tap Sign in to get a link and a code here. Open the link, sign in to {p.company} and type "
                 "the code.")
    return lines


# ── one sign-in ──────────────────────────────────────────────────────

class _Ended(Exception):
    """The sign-in ended without a login: `why` is cancelled, expired,
    failed, off, link, code or silent."""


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
    none. Raises _Ended("link") at any link but the provider's, and
    _Ended("code") at a code of another form. `whole`: the program ended,
    so its last line is whole too."""
    lines = _ANSI_RE.sub("", said).split("\n")
    if not whole:
        lines = lines[:-1]
    linked = False
    for line in lines:
        links = _LINK_RE.findall(line)
        if any(x != p.link for x in links):
            raise _Ended("link")
        if links:
            linked = True
            continue
        word = line.strip()
        if linked and word and " " not in word:
            if p.code.fullmatch(word):
                return word
            raise _Ended("code")
    return None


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
            low = said.lower()
            raise _Ended("off" if "not enabled" in low else "expired" if "timed out" in low else "failed")
        return _new_login(p, home)
    finally:
        _kill(proc)
        proc.stdout.close()


def _new_login(p: Provider, home: Path) -> bytes:
    """The finished login of the new folder, checked to be whole."""
    try:
        raw = _owner_trust.read_owner_file(home / p.login_file)
        tokens = json.loads(raw)["tokens"]
        whole = len(raw) <= LOGIN_MAX and all(
            isinstance(tokens.get(k), str) and tokens[k] for k in ("id_token", "access_token", "refresh_token"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, _owner_trust.OwnerTrustError):
        whole = False
    if not whole:
        raise _Ended("failed")
    return raw


def cut_off_text(key: str) -> str:
    return f":x: {_brand.product()} restarted, so this sign-in stopped. Say `{words(key)}` for a new card."


def _ended_text(p: Provider, why: str) -> str:
    again = f"Say `{words(p.key)}` for a new card."
    return {
        "cancelled": ":no_entry_sign: The sign-in was cancelled.",
        "expired": f":hourglass: The code's time is up. {again}",
        "off": f":x: {p.company} gives no codes to this account now. {p.help}",
        "link": f":x: {p.name} gave a link I do not know, so I stopped the sign-in. {again}",
        "code": f":x: {p.name} gave a code I do not know, so I stopped the sign-in. {again}",
        "silent": f":x: {p.name} gave no code in time. {again}",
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


def _put(p: Provider, account: str, raw: bytes) -> bool:
    """The new login into `account`'s settings folder; whether it is of
    another account than the one before."""
    import codex_login as cl
    said = _store("save", account, raw)
    if said not in ("saved", "same", "changed"):
        raise Refused(f":x: The new {p.name} sign-in could not be saved, and the one before is as it was. "
                      + at_the_computer(p.key, account), f"not saved ({said or 'no answer'})")
    _record(p.key, account)
    if cl.says_signed_in(account) is False:
        raise Refused(f":x: The new {p.name} sign-in was saved and {p.name} does not take it. "
                      + at_the_computer(p.key, account), "not taken")
    return said == "changed"


def _unmark(key: str) -> None:
    """A record that says the model is not used here goes: the owner just
    signed in to it, so the computer answers for it."""
    try:
        import model_routing
        if model_routing.set_up_marks().get(key) is False:
            model_routing.mark_set_up(key, None)
    except Exception as e:  # noqa: BLE001 - the sign-in stands
        print(f"hosted_signin: the set-up record stays: {type(e).__name__}", file=sys.stderr)


def done_text(p: Provider, changed: bool) -> str:
    text = (f":white_check_mark: {p.name} is signed in. If a message got no answer, tap Try again under it, or "
            "send it once more.")
    if changed:
        text += (f"\n:warning: This is a different {p.company} account from the one before. If you did not mean "
                 f"that, say `{words(p.key)}` and sign in to the other one.")
    return text


def run(request: dict, control: int, emit) -> dict:
    """The tapped card's sign-in, start to end; the last line's fields.
    `emit` gets the line of each code."""
    _require_owner()
    nonce = str(request.get("nonce") or "")
    _consume(str(request.get("token") or ""), nonce)
    got, row = _move(nonce, "claimed", "begun")
    p = PROVIDERS.get(str(row.get("provider") or ""))
    accounts = [a for a in row.get("accounts") or [] if a in ("assistant", "owner")]
    if got != "ok" or p is None or not accounts:
        raise Refused(":x: I have no record of this card, so no sign-in started.", "no card")
    exe = trusted_program(p.key)
    if not exe:
        raise Refused(":information_source: " + at_the_computer(p.key), "no trusted program")
    audit("started", provider=p.key, accounts=accounts)
    changed = False
    for n, account in enumerate(accounts, 1):
        home = _new_folder()
        try:
            raw = _sign_in(p, exe, home, lambda code, until, n=n: emit(
                {"status": "code", "n": n, "of": len(accounts), "link": p.link, "code": code, "until": until}),
                control)
            changed = _put(p, account, raw) or changed
        except (_Ended, Refused) as e:
            why = e.why if isinstance(e, Refused) else str(e)
            audit("ended", provider=p.key, account=account, why=why)
            text = e.text if isinstance(e, Refused) else _ended_text(p, why)
            if n > 1:
                text += " The first of the two sign-ins worked, so only the second is left."
            return {"status": "ended", "why": why, "text": text, "saved": n - 1}
        finally:
            shutil.rmtree(home, ignore_errors=True)
        audit("signed in", provider=p.key, account=account, account_changed=changed)
        emit({"status": "saved", "n": n, "of": len(accounts)})
    _unmark(p.key)
    return {"status": "ok", "text": done_text(p, changed), "saved": len(accounts)}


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
    on, and the link and the code while they work. Nothing here is written
    anywhere."""

    def __init__(self, spawn=None):
        self._spawn = spawn or self._start
        self._lock = threading.Lock()
        self._now: dict | None = None
        self._proc = None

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

    def run(self, token: str, on_code, on_saved=None) -> dict:
        """Run the held sign-in to its end; its last line. `on_code(line)`
        is called for each code, once it can be read here."""
        out: dict = {}
        try:
            with self._lock:
                now = self._now
                if now is None or now.get("cancelled"):
                    return {"status": "ended", "why": "cancelled",
                            "text": ":no_entry_sign: The sign-in was cancelled."}
                proc = self._proc = self._spawn()
                proc.stdin.write(json.dumps({"token": token, "nonce": now["nonce"]}) + "\n")
                proc.stdin.flush()
            for line in proc.stdout:
                try:
                    out = json.loads(line)
                except ValueError:
                    continue
                if out.get("status") == "code":
                    with self._lock:
                        if self._now is not None:
                            self._now.update({k: out.get(k) for k in ("n", "of", "link", "code", "until")})
                    on_code(out)
                elif out.get("status") == "saved":
                    with self._lock:
                        if self._now is not None:
                            self._now.update(code="", link="")
                    if on_saved is not None:
                        on_saved(out)
            try:
                proc.wait(20)
            except subprocess.TimeoutExpired:
                pass
        finally:
            with self._lock:
                self._now, proc, self._proc = None, self._proc, None
            if proc is not None and proc.poll() is None:
                # The end of its stdin makes it stop the program it runs; a
                # kill alone would leave that one behind.
                try:
                    proc.stdin.close()
                    proc.wait(15)
                except (OSError, subprocess.TimeoutExpired):
                    proc.kill()
        return out if out.get("status") in ("ok", "ended") else {}

    def cancel(self, nonce: str) -> bool:
        """End the sign-in of this card; True when it was the one that ran."""
        with self._lock:
            if self._now is None or self._now["nonce"] != nonce:
                return False
            self._now.update(cancelled=True, code="", link="")
            if self._proc is not None:
                try:
                    self._proc.stdin.close()
                except OSError:
                    pass
            return True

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
        """What the card shows now; {} with none."""
        with self._lock:
            now = dict(self._now or {})
        if not now.get("code") or time.time() >= float(now.get("until") or 0):
            return {}
        p = PROVIDERS[now["provider"]]
        return {**{k: now[k] for k in ("channel", "id", "n", "of", "link", "code", "until")},
                "name": p.name, "company": p.company, "help": p.help}


LIVE = Live()


# ── the web app's Settings ───────────────────────────────────────────

class LiveSettings:
    """`/api/settings/signin-live`: the link and the code of the sign-in
    that runs, for the owner's own app to draw on its card. `acts`: the web
    front end gives it only to a request that may press a card's buttons."""
    acts = True

    def __init__(self, live: Live | None = None):
        self.live = live or LIVE

    def get(self) -> dict:
        return {"signin": self.live.shown() or None}

    def save(self, body: dict) -> dict:
        raise ValueError("Tap Sign in on the card to start.")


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
        known = cl.UNKNOWN not in states
        return {"ok": True if known else None, "words": "Signed in." if known else "I could not check the sign-in."}
    ok, _why = available("codex")
    said = "Signed out." if bad[0] else "Signed out for sorting your mail."
    if ok:
        return {"ok": False, "words": said, "action": {"label": "Sign in again", "say": words("codex")}}
    account = cl.ASSISTANT if bad[0] else cl.OWNER
    return {"ok": False, "words": said + " Sign in again at the computer:", "step": cl.sign_in_command(account)}


def _claude_row() -> dict:
    import sentinel
    ok, _detail = sentinel._claude_login()
    if ok:
        return {"ok": True, "words": "Signed in."}
    return {"ok": False, "words": "Signed out. Sign in again at the computer:", "step": sentinel.LOGIN_FIX}


def _unknown_row() -> dict:
    return {"ok": None, "words": "I cannot check the sign-in of this one."}


# Each program that runs a model has one sign-in, so its row is by the
# program. One with no row here gets no other program's state.
_ROWS = {"codex": _codex_row, "claude": _claude_row}


if __name__ == "__main__":
    raise SystemExit(main())
