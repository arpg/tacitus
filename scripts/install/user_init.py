#!/usr/bin/env python3
"""
Tacitus: user initialization

Interactive setup for new users. Captures preferences, authenticates
with email/calendar services, and optionally analyzes writing style
from sent mail to build per-contact communication profiles.

The questions are data in scripts/install/setup_questions.py; this
script asks them at the terminal, and scripts/install/setup_web.py asks
the same ones in a browser. Both check an answer with the same code and
write it with the same writer (the write_* functions below).

Usage:
    python3 scripts/install/user_init.py                     # The first-run questions; the rest
                                             # keep their defaults, asked later
    python3 scripts/install/user_init.py --all               # Every question now
    python3 scripts/install/user_init.py --update            # Re-run on existing config
    python3 scripts/install/user_init.py --style-only        # Re-run writing style detection
    python3 scripts/install/user_init.py --phase tone --out FILE
                                             # The style baseline to FILE, not the
                                             # config dir (the container's owner side)
    python3 scripts/install/user_init.py --phase scheduling  # Run a single phase
    python3 scripts/install/user_init.py --phase profile     # The profile and the notice,
                                             # as setup.sh --acknowledged records them
    python3 scripts/install/user_init.py --ea-dir /tmp/test  # Override EA directory
    python3 scripts/install/user_init.py --chat web --web-host host.tailnet.ts.net \
        --web-login you@example.edu         # Talk to the EA in the web chat
    python3 scripts/install/user_init.py --answers tests/install/answers-reviewer.json
                                             # Every answer from a file; no prompt
                                             # reads the terminal (install tests)

This script does NOT modify an existing EA setup unless --update is passed.
"""

import argparse
import copy
import json
import os
import re
import stat
import sys
import textwrap
import time
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import install_plan  # noqa: E402
import owner_steps  # noqa: E402
import product_name  # noqa: E402
import setup_questions as Q  # noqa: E402

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

EA_DIR = Path(os.environ.get("EA_DIR", Path.home() / ".ea"))
CONFIG_DIR = EA_DIR / "config"
STATE_DIR = EA_DIR / "state"
AUTH_DIR = EA_DIR / "auth"

ALL_PHASES = [
    "profile", "identity", "scheduling", "inbox", "autonomy", "groups",
    "deadlines", "style", "chat", "auth", "sorting", "drive", "tone", "reimbursement",
    "vip", "preferences", "push", "state", "summary",
]


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------

# Scripted answers (--answers FILE). When the file is given, every prompt
# takes its answer from it by key and input() is never called: an absent
# key means the prompt's default (what Enter gives), an empty value the
# same, and a required prompt with no default and no key stops the run
# and names the key. The keys are the explicit `key` of each prompt;
# docs/install-testing.md lists them, tests/install/answers-reviewer.json
# is a complete example. Keys the run looked up go in ANSWERS_USED.
# setup_questions.parse reads a value the same way for the setup page.
ANSWERS: dict | None = None
ANSWERS_USED: set[str] = set()
# The full run asks only the first-run questions (setup_questions.LATER);
# --all, --update and a single --phase ask every one.
FIRST_RUN_ONLY = False


def answer_key(question: str) -> str:
    """A key from a question's text, for a prompt with no explicit key."""
    return re.sub(r"[^a-z0-9]+", "-", question.lower()).strip("-")


def _scripted(key: str):
    """(found, value) from the answers file; (False, None) when the run
    is interactive or the key is absent."""
    if ANSWERS is None:
        return False, None
    ANSWERS_USED.add(key)
    if key in ANSWERS:
        return True, ANSWERS[key]
    return False, None


def _read(display: str) -> str:
    """One line from the terminal. With no terminal (Claude Code's Bash
    tool, a pipe) input() meets end of file: the run stops with the way
    to give the answers instead of a traceback."""
    try:
        return input(display)
    except EOFError:
        raise SystemExit(f"\nuser_init.py: no terminal to ask {display.strip()!r} on. "
                         "Run it in a terminal, or give every answer in a file: "
                         "--answers FILE (tests/install/answers-reviewer.json is an example)")


def prompt(question: str, default: str = "", required: bool = False,
           key: str | None = None, check=None) -> str:
    """Ask a question with optional default. Returns stripped input.
    `check(answer)` names what is wrong with a non-empty answer, or None:
    the terminal asks again, an answers file stops the run."""
    key = key or answer_key(question)
    if ANSWERS is not None:
        found, value = _scripted(key)
        answer = Q.parse("text", value, default)
        if not answer:
            if required:
                raise SystemExit(f"--answers: '{key}' ({question}) is required and "
                                 f"{'empty' if found else 'missing'} in the answers file")
            return ""
        err = check(answer) if check else None
        if err:
            raise SystemExit(f"--answers: '{key}' ({question.strip()}): {err}")
        return answer
    if default:
        display = f"{question} [{default}]: "
    else:
        display = f"{question}: "
    while True:
        answer = _read(display).strip() or default
        if not answer:
            if required:
                print("  This field is required.")
                continue
            return ""
        err = check(answer) if check else None
        if err:
            print(f"  {err}")
            continue
        return answer


def prompt_yn(question: str, default: bool = True, key: str | None = None) -> bool:
    """Ask a yes/no question."""
    key = key or answer_key(question)
    if ANSWERS is not None:
        _found, value = _scripted(key)
        return Q.parse("yesno", value, default)
    suffix = "[Y/n]" if default else "[y/N]"
    answer = _read(f"{question} {suffix}: ").strip().lower()
    if not answer:
        return default
    return answer.startswith("y")


def prompt_list(question: str, example: str = "", key: str | None = None) -> list[str]:
    """Ask for a comma-separated list."""
    key = key or answer_key(question)
    if ANSWERS is not None:
        _found, value = _scripted(key)
        return Q.parse("list", value)
    hint = f" (e.g., {example})" if example else ""
    return Q.parse("list", _read(f"{question}{hint}: "))


def prompt_time(question: str, default: str = "09:00", key: str | None = None) -> str:
    """Ask for a time in HH:MM format."""
    return prompt(question, default, key=key,
                  check=lambda answer: Q.problem({"kind": "time"}, answer))


def private_dir() -> Path:
    """The owner-private directory (EA_PRIVATE_DIR, else `.ea-private` in
    this user's passwd home), the way preprocessor/owner_trust.py finds it."""
    import pwd
    if os.environ.get("EA_PRIVATE_DIR"):
        return Path(os.environ["EA_PRIVATE_DIR"])
    return Path(pwd.getpwuid(os.geteuid()).pw_dir) / ".ea-private"


def private_secrets_file() -> Path:
    """The owner-private secrets.env, its directory made 0700 first."""
    priv = private_dir()
    priv.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(priv, 0o700)
    return priv / "secrets.env"


def cannot_read(path: Path, e: OSError) -> SystemExit:
    """The stop for settings that are there and that this login cannot read."""
    return SystemExit(
        f"ERROR: this login cannot read {path} ({e.strerror or e}). Nothing was changed there.\n"
        "  After the root step (deploy/apply-host.sh) the settings open only to a login\n"
        "  made after it: log out of this computer, log in again, and start setup again.")


def present(path: Path) -> bool:
    """True for a file this process can read, False for one that is not
    there. Any other answer stops the run, so settings this login cannot
    read never count as absent and are never written over. (Path.exists
    says False for both on Python 3.14.)"""
    return _open_plain(path, lambda fd: True) is not None


def _open_plain(path: Path, use):
    """`use(fd)` of the plain file at `path`, None when it is not there. The
    open does not wait for a writer, and anything but a plain file stops
    the run, as a file this login cannot read does (cannot_read)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as e:
        raise cannot_read(path, e) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise SystemExit(f"  {path} is not a plain file, so setup stopped and left it as it is. "
                             f"Move it away, then run this again.")
        return use(fd)
    finally:
        os.close(fd)


def _all_bytes(fd: int) -> bytes:
    with os.fdopen(os.dup(fd), "rb") as f:
        return f.read()


def read_settings(path: Path) -> bytes | None:
    """The bytes of a file a phase reads, None when it is not there. In the
    resident's tree the owner reads through resident_io, as it writes
    (resident_tree), so what a phase puts back there is what the resident
    can read itself. A read that is refused stops the run."""
    if not present(path):
        return None
    rio = resident_tree() if path.is_relative_to(EA_DIR) else None
    if rio is None:
        return _open_plain(path, _all_bytes)
    data = rio.read_bytes(path)
    if data is None:
        raise SystemExit(f"  {path} was not read as the assistant's account, so setup stopped and left it as it "
                         f"is. It must be a plain file that account can read. Move it away or replace it, then "
                         f"run this again.")
    return data


def read_lines(path: Path) -> list[str]:
    """The lines of a text file a phase reads (read_settings), [] when it is
    not there. One that is not UTF-8 stops the run."""
    try:
        return (read_settings(path) or b"").decode("utf-8").splitlines()
    except UnicodeDecodeError as e:
        raise SystemExit(f"  {path} holds a character that is not UTF-8 text (byte {e.start + 1}), so setup "
                         f"stopped and left it as it is. Correct that character, then run this again.") from None


def check_settings_readable() -> None:
    """Stop when the settings directory is there and this login cannot list it."""
    try:
        os.listdir(CONFIG_DIR)
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError as e:
        raise cannot_read(CONFIG_DIR, e) from None


# What a damaged settings file reads as: every switch in it that could have
# been closed is closed, and the mode is the narrowest one, since what the
# file said is not known. The other files hold no such switch and read as empty.
CLOSED_WHEN_DAMAGED = {
    "ea-config.json": {
        "profile": "reviewer",
        "ea_enabled": False,  # the pause
        "drafting": False,
        "guestless_events": {"enabled": False},
        "closure": {"hill_climb": False},
        "admissions_filter": {"enabled": False},
    },
    Q.AUTONOMY_FILE: {"inbox_as_completion": {"enabled": False}},
}


def _settings_in(data: bytes) -> dict | None:
    """The settings in a config file's bytes, None when it is damaged: not
    UTF-8, not JSON (or nested too deep to read), or not a JSON object."""
    try:
        doc = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return doc if isinstance(doc, dict) else None


def load_existing(filename: str) -> dict:
    """Load existing config file if it exists, for --update mode. One this
    login cannot read stops the run (present). A damaged one gives its
    closed switches (CLOSED_WHEN_DAMAGED); keep_damaged keeps its text
    when the file is saved."""
    path = CONFIG_DIR / filename
    data = read_settings(path)
    if data is None:
        return {}
    found = _settings_in(data)
    return copy.deepcopy(CLOSED_WHEN_DAMAGED.get(filename, {})) if found is None else found


def template_values(filename: str) -> dict:
    """The shipped template of a config file (config/<filename> in this
    checkout), or {} when there is none."""
    try:
        data = json.loads((Path(__file__).resolve().parents[2] / "config" / filename).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def without_template(existing: dict, template: dict) -> dict:
    """`existing` less every value still equal to the template's: scripts/install/setup.sh
    copies the templates first, and a placeholder ("Your Name", the
    example role) must never be offered as an answer's default."""
    out = {}
    for k, v in (existing or {}).items():
        t = template.get(k, None) if isinstance(template, dict) else None
        if isinstance(v, dict) and isinstance(t, dict):
            out[k] = without_template(v, t)
        elif k in template and v == t:
            continue
        else:
            out[k] = v
    return out


def resident_tree():
    """preprocessor/resident_io.py when the EA tree is the resident's (this
    is the owner, after the root step, on the install's own tree). None in
    any other process (before the root step the tree is this account's own)
    and on any other tree."""
    pre = str(Path(__file__).resolve().parents[2] / "preprocessor")
    if pre not in sys.path:
        sys.path.insert(0, pre)
    import owner_trust
    import resident_io
    if (os.path.realpath(EA_DIR) != os.path.realpath(owner_trust.install_ea_dir())
            or not resident_io.is_owner()):
        return None
    return resident_io


def keep_damaged(path: Path) -> Path | None:
    """Copy a damaged settings file beside itself, before a new one
    replaces it, as <name>.damaged-<time> (the name policy_switches.py
    resume gives one): never over another file, readable by no one the
    original is closed to, and through resident_io on the resident's tree.
    The copy, or None when there is no file or it is sound. A copy that
    cannot be made stops the run, with the file as it was."""
    data = read_settings(path)
    if data is None or _settings_in(data) is not None:
        return None
    rio = resident_tree() if path.is_relative_to(EA_DIR) else None
    mode = path.stat().st_mode & 0o640
    kept = base = path.with_name(f"{path.name}.damaged-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}")
    listed = rio.list_dir(path.parent) if rio else [("", n) for n in os.listdir(path.parent)]
    names = {name for _kind, name in listed or []}
    n = 1
    while kept.name in names:
        n += 1
        kept = base.with_name(f"{base.name}-{n}")
    stop = (f"  {path} is damaged and could not be copied, so it was not replaced. "
            f"Move it away, then run this again.")
    if rio:
        if listed is None or not rio.replace_bytes(kept, data, mode=mode):
            raise SystemExit(stop)
        return kept
    try:
        with open(os.open(kept, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "wb") as f:
            f.write(data)
    except OSError as e:
        raise SystemExit(f"{stop} ({e.strerror or e})") from None
    return kept


def say_kept(path: Path, kept: Path | None, new: dict | None = None, asked: str = "") -> None:
    """The line for a file keep_damaged copied, once the `new` one is there.
    With a mode `asked` for, setup.sh records that one next and says so, so
    the line names none."""
    if kept is None:
        return
    line = (f"  {path.name} was damaged, so {Q.assistant_name()} started a new one. "
            f"Your old file is kept as {kept}.")
    if path.name == "ea-config.json":
        if not asked:
            line += (f" The mode in it is {(new or {}).get('profile')}; `python3 scripts/install/user_init.py "
                     f"--phase profile` changes it.")
        line += (f" {Q.assistant_name()} stays paused, and the switches that let it act stay off, until you "
                 f"turn them on: after setup, run `python3 preprocessor/policy_switches.py resume`, then "
                 f"`python3 preprocessor/policy_switches.py show`.")
    print(line)


def write_as_resident(path: Path, text: str) -> bool:
    """Write a file of the EA tree as the resident, whose files they are
    after the root step (resident_tree), at the mode it has, or 0640.
    False, with nothing written, where the tree is not the resident's. A
    file this login cannot read is not replaced (present)."""
    resident_io = resident_tree()
    if resident_io is None:
        return False
    mode = path.stat().st_mode & 0o777 if present(path) else 0o640
    if not resident_io.replace_text(path, text, mode=mode):
        raise SystemExit(f"  {path} was not written")
    return True


def save_config(filename: str, data: dict, asked: str = ""):
    """Save config JSON to EA_DIR/config/. A damaged file it replaces is
    kept beside it (keep_damaged; `asked` as say_kept has it)."""
    path = CONFIG_DIR / filename
    kept = keep_damaged(path)
    text = json.dumps(data, indent=2) + "\n"
    if not write_as_resident(path, text):
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    print(f"  -> Saved {path}")
    say_kept(path, kept, data, asked)


def close_damaged(filename: str, asked: str = "") -> None:
    """Replace a damaged config file with its closed switches, the old one
    kept beside it (scripts/install/setup.sh, before it reads the file;
    `asked` is the mode its --profile names)."""
    path = CONFIG_DIR / filename
    data = read_settings(path)
    if data is not None and _settings_in(data) is None:
        save_config(filename, load_existing(filename), asked)


def merge_env_file(path: Path, data: dict, mode: int = 0o600):
    """Merge key=value pairs into an env file, preserving existing keys/order."""
    existing: dict = {}
    order: list = []
    for line in read_lines(path):
        if "=" in line and not line.strip().startswith("#"):
            k, v = line.split("=", 1)
            k = k.strip()
            if k not in existing:
                order.append(k)
            existing[k] = v.strip()
    for k, v in data.items():
        if k not in existing:
            order.append(k)
        existing[k] = v
    text = "\n".join(f"{k}={existing[k]}" for k in order) + "\n"
    if path != EA_DIR / ".env" or not write_as_resident(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)
    print(f"  -> Saved {path}")


def web_chat_block(host: str = "", login: str = "", current: dict | None = None) -> dict:
    """The `chat` block that runs the web chat alone: `current` (the block
    ea-config.json has) with `"frontend": "web"`, no shadow, and the web
    block's port 8470 and base path `/chat`; `public_url` is the chat's own
    HTTPS address on the tailnet host, when one is given, and
    `tailscale_login` the owner's login, when given (docs/webchat.md,
    Config). The hardening step copies it into the owner-private chat.json
    once each value is typed back (owner_trust.py seed --chat)."""
    block = json.loads(json.dumps(current)) if isinstance(current, dict) else {}
    web = block.get("web") if isinstance(block.get("web"), dict) else {}
    web.update({"port": Q.WEB_PORT, "base_path": Q.WEB_BASE_PATH})
    host = str(host or "").strip().rstrip(".").lower()
    if host:
        web["public_url"] = f"https://{host}:{Q.WEB_SERVE_PORT}{Q.WEB_BASE_PATH}"
    if str(login or "").strip():
        web["tailscale_login"] = str(login).strip()
    block.update({"frontend": "web", "shadow": "", "web": web})
    return block


def _ea_config():
    """preprocessor/ea_config.py of this checkout: the modes and their
    features."""
    pre = str(Path(__file__).resolve().parents[2] / "preprocessor")
    if pre not in sys.path:
        sys.path.insert(0, pre)
    import ea_config
    return ea_config


def record_switches(values: dict) -> bool:
    """A switch setup turns on, allowed in the owner's copy of the policy
    switches too (preprocessor/policy_switches.py), so the answer holds:
    an owner process takes a switch as on only when the owner's copy
    allows it. Nothing happens outside the install's owner process (a
    scratch tree, a test, the resident's setup in a container), where the
    first owner read copies the answer from the config."""
    pre = str(Path(__file__).resolve().parents[2] / "preprocessor")
    if pre not in sys.path:
        sys.path.insert(0, pre)
    import policy_switches
    return policy_switches.record_setup(values)


def record_identity(addresses=(), domains=(), related_domains=()) -> bool:
    """The addresses and mail domains the person gave at setup, into the
    owner's own copy of them too (preprocessor/owner_identity.py), so the
    answer holds: an owner process counts an address as the person's, or a
    domain as internal, only when the owner's copy names it. Nothing
    happens outside the install's owner process (a scratch tree, a test,
    the resident's setup in a container), where the first owner read
    copies the profile."""
    pre = str(Path(__file__).resolve().parents[2] / "preprocessor")
    if pre not in sys.path:
        sys.path.insert(0, pre)
    try:
        import owner_identity
        return owner_identity.record_setup({
            "addresses": [a for a in addresses if isinstance(a, str) and "@" in a],
            "domains": [d for d in domains if isinstance(d, str) and d.strip()],
            "related_domains": [d for d in related_domains if isinstance(d, str) and d.strip()]})
    except Exception as e:
        print(f"  Your own copy of your addresses was not updated ({str(e)[:120]}). "
              f"Run: python3 preprocessor/owner_identity.py show")
        return False


def has_chat(ctx: dict) -> bool:
    """The install's mode has a chat (assistant or collaborator)."""
    return ctx.get("profile") != "reviewer"


def frontend_now() -> str:
    """The chat platform ea-config.json names now: its chat block's
    frontend, Slack for a file with no chat block (the code's default),
    and with no file yet the template's, the web chat, which setup.sh
    would copy."""
    path = CONFIG_DIR / "ea-config.json"
    data = load_existing("ea-config.json") if present(path) else template_values("ea-config.json")
    block = data.get("chat") if isinstance(data.get("chat"), dict) else {}
    return str(block.get("frontend") or "slack")


def chat_block(frontend: str, web_host: str = "", web_login: str = "") -> dict | None:
    """The `chat` block for ea-config.json: the web block for web; for
    Slack the block with `"frontend": "slack"` when it names another
    platform now (frontend_now), else None, as nothing need change."""
    current = load_existing("ea-config.json").get("chat")
    if frontend == "web":
        return web_chat_block(web_host, web_login, current)
    if frontend == "slack" and frontend_now() != "slack":
        return {**(json.loads(json.dumps(current)) if isinstance(current, dict) else {}),
                "frontend": "slack"}
    return None


def write_chat_config(block: dict):
    """Merge the chat block into ea-config.json, keeping every other key;
    with no file yet it starts from the template, as setup.sh would."""
    path = CONFIG_DIR / "ea-config.json"
    data = load_existing("ea-config.json") if present(path) else template_values("ea-config.json")
    data["chat"] = block
    save_config("ea-config.json", data)


def _recorded_chat(block: dict, chosen: str | None = None) -> str | None:
    """The chat platform this install already chose, offered as the
    default: `chosen` (--chat), a web block, or a Slack block
    that the Slack ids in ~/.ea/.env back (an older template's block says
    Slack with no choice behind it). None when nothing was chosen."""
    if chosen:
        return chosen
    frontend = block.get("frontend") if isinstance(block, dict) else None
    if frontend == "web":
        return frontend
    if frontend == "slack":
        if any(ln.split("=", 1)[0].strip() == "EA_SLACK_CHANNEL_ID" and ln.split("=", 1)[1].strip()
               for ln in read_lines(EA_DIR / ".env") if "=" in ln):
            return "slack"
    return None


def _web_host_of(block: dict) -> str:
    """The tailnet host in the web block's public_url, or ""."""
    web = block.get("web") if isinstance(block, dict) and isinstance(block.get("web"), dict) else {}
    import urllib.parse
    try:
        return urllib.parse.urlsplit(str(web.get("public_url") or "")).hostname or ""
    except ValueError:
        return ""


def section_header(title: str):
    """Print a visible section header."""
    print(f"\n{'='*60}")
    print(f"  {title}")
    print(f"{'='*60}\n")


def detect_system_timezone() -> str:
    """Detect the system timezone, return IANA name or fallback."""
    import subprocess
    # Try macOS systemsetup (Darwin only)
    if sys.platform == "darwin":
        try:
            result = subprocess.run(
                ["systemsetup", "-gettimezone"],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode == 0:
                # Output: "Time Zone: America/Chicago"
                parts = result.stdout.strip().split(":", 1)
                if len(parts) == 2 and parts[1].strip():
                    return parts[1].strip()
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
    # Try timedatectl (Linux/systemd)
    try:
        result = subprocess.run(
            ["timedatectl", "show", "-p", "Timezone", "--value"],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    # Try /etc/timezone (Debian/Ubuntu)
    tz_file = Path("/etc/timezone")
    if tz_file.exists():
        tz = tz_file.read_text().strip()
        if tz:
            return tz
    # Try TZ env var
    tz_env = os.environ.get("TZ", "")
    if tz_env:
        return tz_env
    return "America/New_York"


# ---------------------------------------------------------------------------
# The questions: setup_questions.py, for the terminal and the setup page
# ---------------------------------------------------------------------------

class AnswerError(Exception):
    """Answers a writer refuses, as {answer key: message}; the key "_phase"
    holds a message about the phase as a whole. The terminal prints them
    and stops; the setup page shows each under its field."""

    def __init__(self, errors: dict):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


def use_ea_dir(path) -> None:
    """Point every writer at the EA directory `path`."""
    global EA_DIR, CONFIG_DIR, STATE_DIR, AUTH_DIR
    EA_DIR = Path(path)
    CONFIG_DIR = EA_DIR / "config"
    STATE_DIR = EA_DIR / "state"
    AUTH_DIR = EA_DIR / "auth"


def make_tree() -> None:
    """The directories of a new EA directory."""
    for subdir in ["auth", "state", "logs", "config", "receipts", "letters", "templates"]:
        (EA_DIR / subdir).mkdir(parents=True, exist_ok=True)


def read_vips() -> list[str]:
    """The addresses in vip_senders.txt, comments left out."""
    return [line.strip() for line in read_lines(CONFIG_DIR / "vip_senders.txt")
            if line.strip() and not line.startswith("#")]


def old_profile_answers(answers: dict) -> dict:
    """An answers file that names a profile by its old name gets the mode
    and the switch the old name implied (ea_config.profile_name); a given
    `drafting` answer wins."""
    name = answers.get("profile")
    ec = _ea_config()
    if not isinstance(name, str) or name in ec.PROFILES or name not in ec.LEGACY_PROFILES:
        return answers
    mode, implied = ec.profile_name(name)
    print(f"  --answers: profile {name!r} is an old name; it is {mode!r} now.")
    out = {**answers, "profile": mode}
    if implied.get("drafting") is False:
        out.setdefault("drafting", False)
    return out


def _once(fn):
    """`fn`, called at most once."""
    memo: list = []

    def call():
        if not memo:
            memo.append(fn())
        return memo[0]
    return call


def context(chat: str | None = None, load: bool = True, tz=None, ask_mac: bool = False) -> dict:
    """The facts the questions and the writers read.

    files: the existing user-profile.json, scheduling-preferences.json and
           autonomy-tiers.json, kept where a phase asks nothing (empty when
           `load` is false: a full run without --update);
    ex:    the same, offered as defaults, the profile without the template's
           placeholders;
    profile, chat: what ea-config.json records (`chat` wins over the file);
           the profile is a mode, an old name read as its mode;
    recorded_drafting, recorded_reports: the reviewer's two switches as
           ea-config.json records them;
    acknowledged: whether the README notice is recorded as accepted;
    detected_timezone: `tz`, else this machine's zone, looked up on use;
    recorded_mail_source, recorded_gmail_account: gmail and its account when
           ea-config.json records the Gmail backend;
    recorded_outlook: whether an Outlook account is in use (mail or
           calendar read through Graph, as the template has it);
    found_accounts, account_picks, recorded_mail_pick: the accounts this
           machine knows (setup_accounts.found, read on first use, with
           `ask_mac` on a Mac), what Enter picks from them, and the pick
           whose mail an earlier setup chose;
    recorded_google_calendars: the addresses of the Google calendars the
           scheduling file counts toward free time, whichever phase wrote
           them (what the scheduling phase offers as its answer);
    recorded_gmail_labels: the label answer the Gmail choice records (True,
           False, or None when none was asked);
    gmail_labels_ask: whether a Gmail install's first sign-in asks for
           label changes (gmail_labels_asked);
    sorting_ask, sorting_why, sorting_default, sorting_scheduled: whether
           mail sorting is asked, and what Enter answers (sorting_facts);
    recorded_pack: the pack the install chose (preprocessor/packs.py), or
           None;
    archive_completes: archive-as-completion as the tiers have it, whether
           or not `load` is set (archive_default);
    pack:  the pack the install runs now (current_pack); the identity
           phase's work-kind answer replaces it for the phases after it,
           and only the academic pack is asked the academic questions."""
    cfg = load_existing("ea-config.json")
    files = {name: (load_existing(name) if load else {})
             for name in (Q.PROFILE_FILE, Q.SCHED_FILE, Q.AUTONOMY_FILE)}
    ex = dict(files)
    ex[Q.PROFILE_FILE] = without_template(files[Q.PROFILE_FILE],
                                          template_values(Q.PROFILE_FILE))
    ack = cfg.get("acknowledged") if isinstance(cfg.get("acknowledged"), dict) else {}
    block = cfg.get("chat") if isinstance(cfg.get("chat"), dict) else {}
    ec = _ea_config()
    mode, implied, _ = ec.resolve_profile(cfg)
    recorded = mode if cfg.get("profile") else None
    reports = cfg.get("reports") if isinstance(cfg.get("reports"), dict) else {}
    mail = cfg.get("mail") if isinstance(cfg.get("mail"), dict) else {}
    cal = cfg.get("calendar") if isinstance(cfg.get("calendar"), dict) else {}
    found = Q.accounts_source()
    ea_dir = EA_DIR
    return {
        "files": files,
        "ex": ex,
        "archive_completes": archive_default(),
        "recorded_profile": recorded,
        "profile": recorded or ec.DEFAULT_PROFILE,
        "recorded_drafting": ec.drafting_on(cfg, implied),
        "recorded_reports": reports.get("schedule") if reports.get("schedule")
        in ec.REPORT_SCHEDULES else None,
        "chat": chat or str(block.get("frontend") or "slack"),
        "chat_choice": _recorded_chat(block, chat),
        "web_host": _web_host_of(block),
        "web_login": str((block.get("web") or {}).get("tailscale_login") or "")
        if isinstance(block.get("web"), dict) else "",
        "acknowledged": bool(ack.get("responsibility")),
        "acknowledged_on": str(ack.get("responsibility") or ""),
        "detected_timezone": tz or _once(lambda: detect_system_timezone()),
        "private_dir": str(private_dir()),
        "vips": read_vips(),
        "graph_method": recorded_graph_method(),
        "recorded_mail_source": "gmail" if mail.get("backend") == "gmail" else None,
        "recorded_gmail_account": str(mail.get("account") or "") or None,
        "recorded_google_calendars": google_calendar_addresses(files[Q.SCHED_FILE]),
        "recorded_gmail_labels": mail.get("labels") if isinstance(mail.get("labels"), bool)
        else None,
        "gmail_labels_ask": gmail_labels_asked(str(mail.get("account") or "")),
        **sorting_facts(cfg),
        "recorded_outlook": mail.get("backend", "graph") == "graph"
        or cal.get("backend", "graph") == "graph",
        "found_accounts": _once(lambda: found.found(ea_dir, ask_mac=ask_mac)),
        "account_picks": _once(lambda: found.default_picks(ea_dir)),
        "recorded_mail_pick": _once(lambda: (found.default_picks(ea_dir) or [None])[0]),
        "recorded_pack": recorded_pack(),
        "pack": current_pack(),
    }


def _packs():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "preprocessor"))
    import packs
    return packs


def recorded_pack() -> str | None:
    """The pack this install chose (packs.recorded), or None."""
    try:
        return _packs().recorded(EA_DIR)
    except Exception:
        return None


def current_pack() -> str:
    """The pack this install runs now (packs.current: the choice, else
    academic for an academic profile, else general)."""
    try:
        return _packs().current(EA_DIR)
    except Exception:
        return "general"


def choose_pack(value) -> dict:
    """Record the work-kind answer as the install's pack (packs.choose:
    the owner-private file when setup runs as the owner, and the copy). A
    failure is one line, never a stop."""
    if not value:
        return {"written": False}
    try:
        res = _packs().choose(str(value), EA_DIR)
    except Exception as e:  # setup goes on without it
        print(f"  pack: not recorded ({type(e).__name__})")
        return {"written": False}
    if res.get("written"):
        print(f"  -> Saved {res['path']} (the {res['pack']} pack; packs.py choose changes it)")
    else:
        print(f"  pack: not recorded ({res.get('why')})")
    return res


def gmail_token_file(account: str) -> Path:
    """gmail_client's token file for one account (gmail_client._token_path),
    named here without its Google imports."""
    safe = account.replace("@", "_at_").replace(".", "_")
    return AUTH_DIR / f"google_token_{safe}_gmail.json"


def gmail_takes_labels(mail: dict) -> bool:
    """Whether the Gmail account may change labels: setup recorded a yes to
    it (mail.labels), or the sign-in that is there has the permission, which
    the person can add to it later. A sign-in this account cannot read says
    nothing."""
    if mail.get("labels") is True:
        return True
    try:
        scopes = json.loads(gmail_token_file(str(mail.get("account") or "")).read_text()).get("scopes") or []
    except (OSError, ValueError, AttributeError):
        return False
    return "https://www.googleapis.com/auth/gmail.modify" in (scopes.split() if isinstance(scopes, str) else scopes)


def mac_claude_sorts() -> bool:
    """On a Mac, whether Claude is the one that would sort the mail. Claude
    Code keeps the person's sign-in in the keychain, which a job on the
    schedule cannot open (docs/macos-claude-binary.md). Which model sorts is
    the routing table's word once a model is set up; before that, the answer
    given to install.sh."""
    if sys.platform != "darwin":
        return False
    _ea_config()  # puts preprocessor/ on the path
    try:
        import mail_tagger
        import model_routing
        if mail_tagger._remote_mode():
            return False
        if model_routing.set_up_marks():
            return model_routing.harness_of(model_routing.hosted_model("tagging")) == "claude"
    except Exception:  # a record nobody can read names no other model
        return True
    picked = owner_steps.recorded_models()
    return picked != ("codex",) and not (len(picked) > 1 and owner_steps.recorded_harness() == "codex")


def no_sorting_why(cfg: dict) -> str:
    """Why new mail cannot be sorted here, in words for the person; '' when
    it can. The mailbox must take labels: Outlook does, and Gmail with the
    label permission. A reviewer that only reads changes nothing."""
    mail = cfg.get("mail") if isinstance(cfg.get("mail"), dict) else {}
    backend = mail.get("backend", "graph")
    if not _ea_config().drafting_on(cfg, _ea_config().resolve_profile(cfg)[1]):
        return "this setup only reads your mail, so it puts no labels on it."
    if backend == "gmail" and not gmail_takes_labels(mail):
        return ("your Gmail sign-in does not allow label changes. To allow them: python3 "
                f"preprocessor/gmail_client.py setup --email {mail.get('account') or '<you>'} --labels")
    if backend not in ("graph", "gmail"):
        return "it needs Outlook or Gmail, and your mail is read from this Mac."
    if mac_claude_sorts():
        return ("on a Mac, Claude cannot do it. Your Claude sign-in is in the keychain, which a scheduled job "
                "cannot open. Codex can, or a model of your own. If you have Codex set up: python3 "
                "preprocessor/model_routing.py set-hosted codex --task tagging")
    return ""


def install_at_work() -> bool:
    """The install has run: it has made a briefing or a ledger. A file that
    is there and closed to this login counts."""
    for name in ("briefing-latest.json", "obligations-ledger.db"):
        try:
            os.stat(STATE_DIR / name)
            return True
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return True
    return False


def sorting_facts(cfg: dict) -> dict:
    """What the mail sorting question needs (mail_tagger.py).

    sorting_why: no_sorting_why. sorting_ask: asked where nothing stands
    against it, and always where sorting is on, so that it can be turned
    off. sorting_default: what ea-config.json records, else yes, and no on
    an install at work: it worked without it, so Enter leaves it that way.
    sorting_scheduled: the schedule may be written already, so it follows a
    new answer only after a step of its own (write_sorting)."""
    tagger = cfg.get("mail_tagger") if isinstance(cfg.get("mail_tagger"), dict) else {}
    now = tagger.get("enabled") if isinstance(tagger.get("enabled"), bool) else None
    works, why = install_at_work(), no_sorting_why(cfg)
    return {"sorting_ask": now is True or not why, "sorting_why": why,
            "sorting_default": not works if now is None else now,
            "sorting_scheduled": works or now is not None}


def gmail_labels_asked(account: str = "") -> bool:
    """Whether setup asks a Gmail install to allow label changes at its
    first sign-in: only while `account` (the recorded Gmail account, when
    there is one) has no Gmail sign-in, so an install that has signed in is
    never asked again, and only when the Google client may ask for the scope
    (published_apps.gmail_labels_offered: the person's own client always,
    the published one once its switch is on)."""
    if account and gmail_token_file(account).exists():
        return False
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "preprocessor"))
    import published_apps
    return published_apps.gmail_labels_offered(AUTH_DIR / "google_client_secret.json")


def recorded_graph_method() -> str:
    """The Graph method ~/.ea/.env records for the user's own registration
    (GRAPH_CLIENT_ID and GRAPH_AUTH_METHOD both set), else "". With the
    project's published app on offer, it keeps an existing registration's
    method as the auth phase's default."""
    env = {}
    for line in read_lines(EA_DIR / ".env"):
        if "=" in line and not line.strip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    method = env.get("GRAPH_AUTH_METHOD", "")
    if env.get("GRAPH_CLIENT_ID") and method in ("confidential", "device_code", "interactive"):
        return method
    return ""


def print_why(text: str, indent: str = "  ") -> None:
    """A step's or a question's why (setup_questions.WHY), wrapped, with
    the assistant's name in it."""
    import textwrap
    if text:
        print(textwrap.fill(Q.named(text), width=72, initial_indent=f"{indent}Why: ",
                            subsequent_indent=indent + "     "))


def print_intro(pid: str, ctx: dict) -> None:
    ph = Q.phase(pid)
    section_header(ph["header"])
    for line in ph.get("intro") or []:
        if "{private_dir}" in line:
            line = line.replace("{private_dir}", str(ctx.get("private_dir") or private_dir()))
        print(Q.named(line))
    if ph.get("why"):
        print_why(ph["why"])
        print()


def print_notice() -> None:
    """The README's "Your responsibility" paragraph, word for word."""
    import textwrap
    for para in Q.notice_text().split("\n"):
        print(textwrap.fill(para, width=72, initial_indent="  ", subsequent_indent="  "))
        print()


def ask_accounts(q: dict, label: str, default: list, ctx: dict) -> list:
    """The accounts list at the terminal: the accounts this machine knows,
    numbered, the ones that cannot be picked after them with why, then one
    answer: numbers, or kind:address for an account not listed. From an
    answers file, the picks as kind:address."""
    key = q["key"]
    if ANSWERS is not None:
        got = Q.parse("accounts", _scripted(key)[1]) or list(default)
        err = Q.problem(q, got)
        if err:
            raise SystemExit(f"--answers: '{key}' ({label.strip()}): {err}")
        return Q.typed(q, got)
    def show() -> tuple[list, bool]:
        offer = Q.account_offer(ctx)
        pickable = [o for o in offer["options"] if o["pickable"]]
        print("  Accounts this computer knows:")
        for n, o in enumerate(pickable, 1):
            print(f"    {n}) {Q.accounts_source().option_text(o)}")
        for o in offer["options"]:
            if not o["pickable"]:
                print(f"    -  {Q.accounts_source().option_text(o)}")
        if not pickable:
            print("    (none found)")
        can_ask = bool(offer.get("mac") and offer["mac"].get("can_ask"))
        if offer.get("mac"):
            print(f"  {offer['mac']['say']}")
            if can_ask:
                print("  Type mac to look in Mail and Calendar now: macOS asks on this Mac's screen.")
                print(textwrap.fill(offer["mac"].get("before") or Q.accounts_source().mac_before(),
                                    width=72, initial_indent="  ", subsequent_indent="  "))
        print(f"  Something else? Ask in {Q.accounts_source().DISCUSSIONS}.")
        return pickable, can_ask

    pickable, can_ask = show()
    shown = ", ".join(default)
    while True:
        raw = _read(f"{label}: numbers, or kind:address such as outlook:you@example.edu "
                    f"or gmail:you@gmail.com [{shown}]: ").strip()
        if can_ask and raw.lower() == "mac":
            print("  Waiting for your answer on this Mac's screen...")
            found = Q.accounts_source().found(EA_DIR, ask_mac=True)
            ctx["found_accounts"] = found
            pickable, can_ask = show()
            continue
        items = []
        for item in Q.parse("accounts", raw):
            if item.isdigit() and 1 <= int(item) <= len(pickable):
                items.append(pickable[int(item) - 1]["value"])
            else:
                items.append(item)
        got = items or list(default)
        err = Q.problem(q, got)
        if not err:
            return Q.typed(q, got)
        print(f"  {err}")


def ask_phase(pid: str, ctx: dict) -> dict:
    """The phase's answers, asked at the terminal or taken from the answers
    file: the questions of setup_questions.py, in their order, each with
    its notes, default and check."""
    def answer(q, default, values):
        for line in q.get("note") or []:
            print(Q.named(line))
        if q.get("notice"):
            print_notice()
        if ANSWERS is None:
            print_why(q.get("why") or "")
        label = Q.label_of(q, values)
        key, kind = q["key"], q["kind"]
        if kind == "accounts":
            return ask_accounts(q, label, default, ctx)
        if q.get("choices_from"):
            rows = q["choices"]
            if len(rows) == 1:
                return rows[0][0]
            if ANSWERS is None:
                for row in rows:
                    print(f"    {row[2]}) {row[1]}")
        if kind == "yesno":
            got = prompt_yn(label, default=default, key=key)
            err = Q.problem(q, got)
            if err:
                raise SystemExit(f"  {err}")
            return got
        if kind == "list":
            while True:
                got = prompt_list(label, Q.example_of(q, values, ctx), key=key) or list(default)
                err = Q.problem(q, got)
                if not err:
                    return got
                if ANSWERS is not None:
                    raise SystemExit(f"--answers: '{key}' ({label.strip()}): {err}")
                print(f"  {err}")
        got = prompt(label, default, required=bool(q.get("required")), key=key,
                     check=lambda text: Q.problem(q, text))
        return Q.typed(q, got)

    if FIRST_RUN_ONLY:
        # The first run asks only its own questions; a later one takes its
        # default, the value Enter would give it.
        ask = answer

        def answer(q, default, values):  # noqa: F811
            return Q.typed(q, default) if q.get("later") else ask(q, default, values)
    again = None
    spec = Q.phase(pid).get("again")
    if spec and ANSWERS is None and not (FIRST_RUN_ONLY and spec.get("later")):
        # An answers file gives one entry: the loop's questions share their keys.
        def again(values):
            return prompt_yn(Q.label_of(spec, values), default=Q.default_of(spec, values, ctx),
                             key=spec["key"])
    return Q.walk(pid, ctx, answer, "terminal", again)


# ---------------------------------------------------------------------------
# The writers: one per phase, the same for the terminal and the setup page
# ---------------------------------------------------------------------------

def write_profile(values: dict, ctx: dict) -> dict:
    """The mode (with its version marker) and, once, the date the notice
    was accepted, in ea-config.json, as scripts/install/setup.sh --profile
    <name> --acknowledged records them; for the reviewer also "drafting"
    and reports.schedule. With no file yet it starts from the template,
    which setup.sh would have copied first; setup.sh run later keeps them."""
    path = CONFIG_DIR / "ea-config.json"
    data = load_existing("ea-config.json") if present(path) else template_values("ea-config.json")
    data["profile"] = values["profile"]
    data["profile_version"] = _ea_config().PROFILE_VERSION
    if values["profile"] == "reviewer":
        if values.get("drafting") is False:
            data["drafting"] = False
        elif values.get("drafting") is True and data.get("drafting") is False:
            data["drafting"] = True
        if values.get("reports"):
            block = data.get("reports") if isinstance(data.get("reports"), dict) else {}
            data["reports"] = {**block, "schedule": values["reports"]}
    ack = data.get("acknowledged") if isinstance(data.get("acknowledged"), dict) else {}
    if values.get("acknowledged") and not ack.get("responsibility"):
        ack["responsibility"] = date.today().isoformat()
        data["acknowledged"] = ack
    save_config("ea-config.json", data)
    if values.get("drafting") is True:
        record_switches({"drafting": True})
    return data


def write_identity(values: dict, ctx: dict) -> dict:
    """user-profile.json: the identity answers and the `institution` block
    (preprocessor/institution.py documents every key). Keys the phase
    does not ask about (gmail_accounts, family, the notes, the
    institution's boilerplate and letterhead) stay as the file has them.
    The other addresses go to `alt_emails`, one of the keys
    institution.owner_addresses reads; the calendar accounts are read
    for their calendars and never count as the user."""
    kept = ctx["files"][Q.PROFILE_FILE]
    raw_inst = kept.get("institution") if isinstance(kept.get("institution"), dict) else {}
    profile = {
        "name": values["full-name"],
        "email": values["work-email"],
        "role_description": values["role-description"],
        "department": values["department"],
        "university": values["university"],
        "office": values["office"],
        "slack_channel_name": values["slack-channel-name"],
        "bio_blurb": values["bio-blurb"],
        "calendar_accounts": values["calendar-accounts"],
    }
    others = values.get("other-addresses")
    if isinstance(others, list) and (others or "alt_emails" in kept):
        profile["alt_emails"] = others
    letterhead = raw_inst.get("letterhead")
    profile["institution"] = {
        "name": values["institution-name"],
        "domains": [d.lower().lstrip("@") for d in values["institution-domains"]],
        "related_domains": [d.lower().lstrip("@") for d in values["institution-related-domains"]],
        "safety_rail_domain": values["institution-safety-rail-domain"].lower().lstrip("@"),
        "video": {"platform": values["video-platform"], "link": values["video-link"]},
        "boilerplate_tokens": list(raw_inst.get("boilerplate_tokens") or []),
        "boilerplate_phrases": list(raw_inst.get("boilerplate_phrases") or []),
        "letterhead": letterhead if isinstance(letterhead, dict) and letterhead else {
            "template_dir": "~/.ea/templates/letterhead",
            "asset_dirs": [],
            "required_assets": [],
        },
    }
    # The Create button reads the top-level link when it adds the meeting
    # link to an event; the institution block carries the same value.
    profile["zoom_link"] = profile["institution"]["video"]["link"]
    merged = dict(kept)
    merged.update(profile)
    save_config(Q.PROFILE_FILE, merged)
    record_identity([profile["email"], *(others if isinstance(others, list) else [])],
                    profile["institution"]["domains"], profile["institution"]["related_domains"])
    choose_pack(values.get("work-kind"))
    adopt_role_vocabulary(earlier=_is_address(kept.get("email")))
    return merged


# The templates' example addresses: a profile that still holds one was never answered.
PLACEHOLDER_EMAILS = {"you@example.edu", "you@example.com", "you@gmail.com"}


def _is_address(value) -> bool:
    """An address the user gave, not a template's placeholder."""
    return isinstance(value, str) and "@" in value and value.strip().lower() not in PLACEHOLDER_EMAILS


def adopt_role_vocabulary(earlier: bool = False) -> dict:
    """The role vocabulary (preprocessor/role_vocabulary.py): an academic
    profile with no role-vocabulary.json gets the academic example as its
    file, once (the owner-private file when setup runs as the owner, else
    the EA tree's). `earlier` (the profile was answered before this run)
    adds the house-style lines every install had before the vocabulary.
    Never replaces a file; a failure is one line, never a stop."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "preprocessor"))
        import role_vocabulary

        res = role_vocabulary.adopt(EA_DIR, earlier=earlier)
    except Exception as e:  # setup goes on without it
        print(f"  role vocabulary: not written ({type(e).__name__})")
        return {"written": False}
    if res.get("written"):
        print(f"  -> Saved {res['path']} (the academic words; edit it to change them)")
    return res


def _google_entries(prefs: dict) -> list[tuple[str, dict]]:
    """The (key, entry) pairs of the Google calendars in `prefs["calendars"]`."""
    cals = prefs.get("calendars") if isinstance(prefs.get("calendars"), dict) else {}
    return [(k, c) for k, c in cals.items()
            if isinstance(c, dict) and c.get("type") == "google_calendar_mcp" and c.get("email")]


def google_calendar_addresses(prefs: dict) -> list[str]:
    """The addresses of the Google calendars in `prefs`, each once, in file order."""
    seen: dict[str, None] = {}
    for _k, c in _google_entries(prefs):
        seen.setdefault(str(c["email"]), None)
    return list(seen)


def write_scheduling(values: dict, ctx: dict) -> dict:
    """scheduling-preferences.json. The reply styles (the style phase) and
    the VIP contacts the EA learned stay as the file has them, so this
    phase can run again; so do the keys it does not ask about
    (ea_managed_calendar, the family calendars, their notes). A Google
    calendar the answer still names stays as the file has it (its key and
    fields, a hand-set `blocks_availability` among them), one the answer
    adds is new, and one the answer leaves out is removed."""
    kept = ctx["files"][Q.SCHED_FILE]
    vip_end = values["vip-end-time"]
    style = kept.get("response_style")
    vips = kept.get("vip_contacts")
    prefs = {
        "timezone": values["timezone"],
        "_preferences_note": (
            "Day/time scheduling preferences (working hours, no-meeting blocks, "
            "lunch, no-meeting days, morning preference) live as tokened recurring "
            "events on the EA-Managed calendar, NOT here. See skills/scheduling-rules.md."),
        "calendars": {
            "outlook": {
                "type": "graph_api",
                "note": "Primary work calendar, read via Graph API in preprocessor",
            },
        },
        "slot_selection": {
            "preferred_duration_minutes": values["default-duration-minutes"],
            "prefer_contiguous": values["cluster-meetings"],
            "contiguous_note": "If I have a meeting at 10:00-10:30, prefer suggesting 10:30 or 9:30 over a random 2pm slot. Cluster meetings together to preserve focus blocks.",
            "max_slot_duration_to_propose_minutes": 60,
            "vip_override": f"If user says someone is 'very important' or 'VIP', expand to all available times within working hours extended to {vip_end}, and remember that person as VIP for future requests.",
        },
        "response_style": style if isinstance(style, dict) else {},  # the style phase writes it
        "vip_contacts": vips if isinstance(vips, dict) else {
            "note": "Populated automatically when user says someone is important in Slack.",
            "addresses": [],
        },
    }
    held = {}
    for k, c in _google_entries(kept):
        held.setdefault(str(c["email"]).lower(), (k, c))
    old_cals = kept.get("calendars") if isinstance(kept.get("calendars"), dict) else {}
    # Calendars of another kind that another phase or the owner wrote stay.
    for k, c in old_cals.items():
        if k not in prefs["calendars"] and not (isinstance(c, dict) and c.get("type") == "google_calendar_mcp"):
            prefs["calendars"][k] = c
    fresh = 0
    for acct in values["google-calendars"]:
        if acct.lower() in held:
            key, entry = held[acct.lower()]
            prefs["calendars"][key] = entry
            continue
        while True:
            key = "google_primary" if fresh == 0 else f"google_{fresh + 1}"
            fresh += 1
            if key not in prefs["calendars"]:
                break
        prefs["calendars"][key] = {
            "email": acct,
            "type": "google_calendar_mcp",
            "blocks_availability": True,
        }
    merged = {k: v for k, v in kept.items() if k not in prefs}
    merged.update(prefs)
    save_config(Q.SCHED_FILE, merged)
    return merged


def write_inbox(values: dict, ctx: dict | None = None) -> dict:
    """preprocessor-config.json; returns what the autonomy phase reads."""
    inbox_zero = values["inbox-zero"]
    archive_completes = bool(values.get("archive-as-completion")) if inbox_zero else False
    if not inbox_zero:
        print("  Archive-as-completion disabled (not applicable in relaxed mode).\n")
    stale_days = values["stale-thread-days"]
    preproc = {
        "stale_thread_days": stale_days,
        "stale_thread_days_weekly_audit": max(stale_days - 1, 1),
        "writing_style_window_days": 14,
        "inbox_philosophy": {
            "mode": "inbox_zero" if inbox_zero else "relaxed",
            "read_entire_inbox": inbox_zero,
        },
    }
    save_config("preprocessor-config.json", preproc)
    return {
        "inbox_zero": inbox_zero,
        "archive_completes": archive_completes,
        "stale_days": stale_days,
    }


def _owner_tiers():
    """preprocessor/autonomy_tiers.py in the owner's process, which keeps
    tiers of its own beside the copy in config; None in any other."""
    pre = str(Path(__file__).resolve().parents[2] / "preprocessor")
    if pre not in sys.path:
        sys.path.insert(0, pre)
    try:
        import autonomy_tiers
    except ImportError:
        return None
    return autonomy_tiers if autonomy_tiers._owner() else None


def archive_default() -> bool:
    """archive-as-completion with no answer to its question: what the tiers
    in use say (the owner's own, else the copy in config), off when that
    file is damaged, and on when no file has a value."""
    tiers = _owner_tiers()
    for path in ([tiers.store_path()] if tiers else []) + [CONFIG_DIR / Q.AUTONOMY_FILE]:
        data = read_settings(path)
        if data is None:
            continue
        found = _settings_in(data)
        if found is None:
            return False
        block = found.get("inbox_as_completion")
        on = block.get("enabled") if isinstance(block, dict) else None
        return on if isinstance(on, bool) else True
    return True


CONSERVATIVE_TIERS = {
    "draft_email_response": {
        "tier": "ask-first",
        "note": "Draft a reply. It goes out only when you press Send.",
    },
    "send_scheduling_availability": {
        "tier": "ask-first",
        "promotable_per_contact": True,
        "note": "Can be promoted to do-and-tell for specific contacts.",
    },
    "upload_letter_of_recommendation": {
        "tier": "ask-first",
        "note": "Upload an approved letter through a tool.",
    },
    "draft_letter": {
        "tier": "ask-first",
        "note": "Draft a letter someone asked you to write.",
    },
    "draft_review": {
        "tier": "ask-first",
        "note": "Draft a review's report from your points.",
    },
    "fill_form": {
        "tier": "ask-first",
        "note": "Fill in a form from your records.",
    },
    "draft_report": {
        "tier": "ask-first",
        "note": "Draft a report you owe.",
    },
    "prep_reimbursement_email": {
        "tier": "ask-first",
        "note": "Compile the receipts and draft the reimbursement email. It goes out only when you press Send.",
    },
    "create_calendar_hold": {
        "tier": "ask-first",
        "note": "Block focus time or travel time.",
    },
    "archive_organize_inbox": {
        "tier": "ask-first",
        "note": "Move processed items, apply categories.",
    },
    "update_obligations_ledger": {
        "tier": "fire-and-forget",
        "note": "Internal bookkeeping. Always autonomous.",
    },
    "post_slack_summary": {
        "tier": "fire-and-forget",
        "note": "Briefings and status updates. Always autonomous.",
    },
}


def tiers_in_use() -> dict:
    """The tiers as they are when a phase writes them: the owner's own in
    the owner's process, where the copy in config is no word of the
    owner's, else the file. {} for none and for a damaged one. Tiers that
    fail the trust checks, or that are there and could not be read or
    taken over, stop the run: what they hold is not lost unsaid."""
    tiers = _owner_tiers()
    if tiers is None:
        return load_existing(Q.AUTONOMY_FILE)
    try:
        return tiers.owner_load()
    except ValueError:
        return {}
    except (OSError, tiers._owner_trust.OwnerTrustError) as e:
        mine, view = tiers.store_path(), Path(tiers.TIERS_FILE)
        if (isinstance(e, OSError) and not present(mine)
                and not (present(view) and _settings_in(view.read_bytes()) is not None)):
            return {}
        raise SystemExit(f"  The autonomy settings were not changed ({mine}): {e}") from None


def _kept_block(old, new: dict, choice: str = "", *about: str) -> dict:
    """`new` over what the block held before. The keys `about` the old
    choice (the record of it from chat, a note that explains it) go when
    this run changes the `choice`."""
    old = dict(old) if isinstance(old, dict) else {}
    if old.get(choice) != new.get(choice):
        old = {k: v for k, v in old.items() if k not in about}
    return {**old, **new}


def write_autonomy(values: dict, ctx: dict, archive_completes: bool) -> dict:
    """autonomy-tiers.json. What the phase does not ask about stays: the
    permissions given for one contact, the other keys, and the tasks it has
    no question for. "Ask first for every task" covers those tasks also, so
    only the ones that ask first or need a button stay then."""
    tiers = _owner_tiers()
    # With no tiers of the owner's own yet, the read takes the copy over.
    taken_over = tiers is not None and not present(tiers.store_path())
    held = tiers_in_use()
    rows = held.get("task_tiers") if isinstance(held.get("task_tiers"), dict) else {}
    # The template's name for the task asked about as archive_organize_inbox.
    rows = {k: v for k, v in rows.items() if k != "archive_email"}
    if values["conservative-defaults"]:
        task_tiers = {k: dict(v) for k, v in CONSERVATIVE_TIERS.items()}
        rows = {k: v for k, v in rows.items() if k in task_tiers or isinstance(v, dict)
                and v.get("tier") in ("ask-first", "button-required")}
    else:
        task_tiers = {task: {"tier": values["tier-" + task.replace("_", "-")]}
                      for task, _desc, _tier in Q.TASK_TYPES}
    task_tiers = {**rows, **{k: _kept_block(rows.get(k), v, "tier", "promoted", "note")
                             for k, v in task_tiers.items()}}
    # The template's example contact is nobody's permission.
    examples = template_values(Q.AUTONOMY_FILE).get("per_contact_overrides") or {}
    contacts = held.get("per_contact_overrides")
    contacts = {k: v for k, v in (contacts if isinstance(contacts, dict) else {}).items()
                if not k.startswith("_") and v != examples.get(k)}
    rules = held.get("escalation_rules")
    autonomy = {
        **held,
        "_doc": "Controls how much autonomy the EA has for different task types.",
        "task_tiers": task_tiers,
        "per_contact_overrides": {
            "_doc": "When user says 'for Dr. Smith, just send scheduling' in Slack, add an entry here.",
            **contacts,
        },
        "inbox_as_completion": _kept_block(held.get("inbox_as_completion"), {
            "_doc": "When enabled, archiving an email automatically closes the corresponding ledger item.",
            "enabled": archive_completes,
        }, "enabled", "changed"),
        "escalation_rules": {
            "never_autonomous": [
                "Sending email to anyone outside the organization for the first time",
                "Anything involving money, contracts, or legal commitments",
                "Responding to senior leadership, program officers, or deans",
                "Declining invitations or requests",
            ],
            **(rules if isinstance(rules, dict) else {}),
            "promote_after_n_successes": _kept_block(
                rules.get("promote_after_n_successes") if isinstance(rules, dict) else None,
                {"threshold": values["auto-promote-threshold"]}),
        },
    }
    _save_autonomy(autonomy)
    if contacts:
        line = f"  The settings for {len(contacts)} contact{'' if len(contacts) == 1 else 's'} "
        print(line + (f"come from {tiers.TIERS_FILE}. Check that they are yours: {', '.join(map(repr, contacts))}"
                      if taken_over else "stay as they are."))
    return autonomy


def _save_autonomy(autonomy: dict) -> None:
    """The tiers: as the owner (setup), the owner's own tiers and the copy
    in config (autonomy_tiers.save); in any other process the file alone."""
    tiers = _owner_tiers()
    if tiers is None:
        save_config(Q.AUTONOMY_FILE, autonomy)
        return
    files = (tiers.store_path(), Path(tiers.TIERS_FILE))
    kept = [(path, keep_damaged(path)) for path in files]
    tiers.save(autonomy)
    print(f"  -> Saved {files[0]} and {files[1]}")
    for path, copied in kept:
        say_kept(path, copied)


def write_groups(values: dict, ctx: dict | None = None) -> dict:
    """group-senders.json: each group with at least one address."""
    groups = {}
    for entry in values["_entries"] if values["groups-configure"] else []:
        name, addresses = entry["group-name"], entry["group-addresses"]
        if addresses:
            groups[name] = addresses
            print(f"  Added group '{name}' with {len(addresses)} addresses.")
    save_config("group-senders.json", groups)
    return groups


def write_deadlines(values: dict, ctx: dict | None = None) -> dict:
    """deadline-senders.json: sender domain -> category."""
    senders = {}
    for entry in values["_entries"] if values["deadlines-configure"] else []:
        senders[entry["deadline-domain"]] = entry["deadline-category"]
    save_config("deadline-senders.json", senders)
    return senders


def write_style(values: dict, ctx: dict | None = None) -> dict:
    """The reply styles, into scheduling-preferences.json as it is now."""
    style = {
        "default": values["style-default"],
        "internal": values["style-internal"],
        "external_academic": values["style-external-academic"],
        "student": values["style-student"],
    }
    prefs = load_existing(Q.SCHED_FILE)
    prefs["response_style"] = style
    save_config(Q.SCHED_FILE, prefs)
    return style


def published_graph_env(profile: str | None) -> dict:
    """The ~/.ea/.env keys for the project's published Graph app: the
    user's own client id, method, tenant and scopes cleared (an earlier
    registration's values would win over the app). The scopes go in the
    owner-private file (published_graph_private)."""
    return {"GRAPH_AUTH_METHOD": "", "GRAPH_CLIENT_ID": "", "GRAPH_AUTHORITY": "",
            "GRAPH_SCOPES": ""}


def published_graph_private(profile: str | None, drafting: bool = True) -> dict:
    """The owner-private secrets.env keys for the published app:
    GRAPH_SCOPES, the least the mode needs (preprocessor/published_apps.py;
    a reviewer with drafting off reads only). An owner process takes the
    published app's settings only from there (graph_client,
    PUBLISHED_SETTING_KEYS)."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "preprocessor"))
    import published_apps
    return {"GRAPH_SCOPES": " ".join(published_apps.graph_scopes(profile, drafting))}


def graph_sign_in(method: str) -> None:
    """The Microsoft Graph sign-in, in this process (the terminal only)."""
    print("\n  Starting Graph API authentication...")
    print("  This will open a browser window for Microsoft login.\n")
    try:
        import importlib
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "preprocessor"))
        import graph_client as graph
        importlib.reload(graph)  # re-read the env vars set before the call
        if method == "confidential":
            # Sign in, discover the app's granted scopes, and align the
            # requested scopes to them (default stays the full superset).
            info = graph.setup_confidential_and_align()
            print(f"  Signed in as {info['user']}.")
            print(f"  App grants: {', '.join(info['granted']) or '(none)'}")
            print(f"  Requesting scopes: {', '.join(info['aligned_short'])}")
            merge_env_file(
                EA_DIR / ".env",
                {"GRAPH_SCOPES": " ".join(info["aligned_short"])})
            if info["dropped_short"]:
                print("  Dropped (not granted by your app): "
                      f"{', '.join(info['dropped_short'])}")
                print("  Ask your Entra admin to add these if you need "
                      "those features.")
        else:
            graph.authenticate()
        print("  Graph API authentication successful!")
    except Exception as e:
        print(f"  Graph API auth failed: {e}")
        print("  Retry later: python3 preprocessor/graph_client.py")


def google_sign_in() -> None:
    """The Google Calendar sign-in, in this process (the terminal only)."""
    secret_file = AUTH_DIR / "google_client_secret.json"
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "preprocessor"))
    import published_apps
    if not published_apps.google_client_source(secret_file):
        print(f"\n  Place your Google OAuth2 client secret at:")
        print(f"    {secret_file}")
        print("  Then re-run: python3 scripts/install/user_init.py --phase auth")
        print("  See docs/SETUP.md 'Google OAuth app' for how to create the secret.")
        return
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "preprocessor"))
        import google_calendar_client as gcal
        gcal.setup_all_accounts()
        print("  Google Calendar authentication successful!")
    except Exception as e:
        print(f"  Google Calendar auth failed: {e}")
        print("  You can set this up later.")


def gmail_sign_in_commands(account: str, labels: bool = False) -> list[str]:
    """The two sign-ins a Gmail install needs: Gmail, then the same
    account's Google Calendar. With `labels` the Gmail sign-in also asks to
    allow label changes."""
    return [f"python3 preprocessor/gmail_client.py --setup --email {account}"
            + (" --labels" if labels else ""),
            "python3 preprocessor/google_calendar_client.py --setup"]


def add_gmail_account_to_profile(account: str, key: str = "gmail_accounts") -> None:
    """The Gmail account into user-profile.json's gmail_accounts, an owner
    address key (institution.OWNER_ADDRESS_KEYS), so the person's own mail
    from it reads as theirs when it differs from the work email. Appended
    once, after any account already listed (the first one is the account
    drafts come from), and only to a profile that exists: no profile means
    a fresh install, which the identity phase writes. `key` names another
    owner address list (alt_emails, for an Outlook account that is not the
    work address)."""
    if not present(CONFIG_DIR / Q.PROFILE_FILE):
        return
    prof = load_existing(Q.PROFILE_FILE)
    listed = prof.get(key)
    listed = [a for a in listed if isinstance(a, str)] if isinstance(listed, list) else []
    if account.strip().lower() in {a.strip().lower() for a in listed}:
        record_identity([account])
        return
    prof[key] = listed + [account]
    save_config(Q.PROFILE_FILE, prof)
    record_identity([account])


def write_backend_choice(choice: dict, availability: str) -> dict:
    """Where mail and calendars are read ({kind: {"backend", "account"}}),
    into both copies: ea-config.json, the resident's, and <private
    dir>/accounts.json, the one owner processes read (preprocessor/
    accounts.py); with availability.provider. A Graph block keeps no
    account. Returns ea-config.json as written."""
    path = CONFIG_DIR / "ea-config.json"
    data = load_existing("ea-config.json") if present(path) else template_values("ea-config.json")
    for kind, block in choice.items():
        data[kind] = {"backend": block["backend"]} if block["backend"] == "graph" else dict(block)
    data["availability"] = {**(data.get("availability") if isinstance(data.get("availability"), dict)
                               else {}), "provider": availability}
    save_config("ea-config.json", data)
    save_owner_choice(choice)
    return data


def _accounts():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "preprocessor"))
    import accounts
    return accounts


def save_owner_choice(choice: dict) -> None:
    """<private dir>/accounts.json. A file there that fails the owner checks
    is not replaced: the line says why and what to run, and setup goes on."""
    accounts = _accounts()
    import owner_trust
    try:
        owner = accounts.write_owner_choice(choice)
    except owner_trust.OwnerTrustError as e:
        print(f"  -> Not saved, so no mail and no main calendar is read yet: {e}. Then run setup again.")
        return
    print(f"  -> Saved {owner} (the copy {Q.assistant_name()}'s own jobs read)")


def add_google_calendar(account: str, key: str | None = None) -> None:
    """One Google account's calendar into scheduling-preferences.json's
    calendars, counting toward free time, once: under `key`, else the first
    free name of gmail, gmail_2, ..."""
    prefs = load_existing(Q.SCHED_FILE)
    cals = prefs.get("calendars") if isinstance(prefs.get("calendars"), dict) else {}
    if any(isinstance(c, dict) and str(c.get("email") or "").lower() == account
           for c in cals.values()):
        return
    if key is None:
        key = next(k for k in ("gmail", *(f"gmail_{n}" for n in range(2, 100))) if k not in cals)
    cals = {**cals, key: {"type": "google_calendar_mcp", "email": account,
                          "blocks_availability": True}}
    prefs["calendars"] = cals
    save_config(Q.SCHED_FILE, prefs)


def kept_mac_calendar() -> dict | None:
    """The calendar block to write again when the owner's copy reads the
    calendars on this Mac, and the mail from elsewhere, else None. That
    choice is made by hand (docs/macos-native-accounts.md, "Read the
    calendars on this Mac") and the accounts list has no row for it, so no
    pick there takes it back. With the mail from this Mac too, both came
    from one row, and another pick takes both. Only
    the owner's copy counts: the resident can write ea-config.json. A copy
    that cannot be read keeps nothing; write_auth says so."""
    doc, _err = _accounts().owner_choice()
    backends = [((doc or {}).get(k) or {}).get("backend") for k in ("mail", "calendar")]
    if backends[1] != "macos" or backends[0] == "macos":
        return None
    return {"backend": "macos", "account": ""}


# Seconds one question to the Tacitus app on a Mac may take (it holds one
# about a permission for 15), and that setup waits for the person's answer.
MAC_APP_S = 20
MAC_ANSWER_S = 90


def install_mac_app() -> str:
    """Put the Tacitus app that reads Mail and Calendar on this Mac
    (scripts/native_app.py), for the person who runs setup. A failure does
    not stop setup: the sentence that says why, else ""."""
    if sys.platform != "darwin":
        return ""
    import contextlib
    import io
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    print("  Putting the Tacitus app, which reads your mail and calendar, on this Mac. macOS then asks "
          "whether it may: answer on this Mac's screen.", flush=True)
    try:
        import native_app
        with contextlib.redirect_stdout(io.StringIO()):  # its next steps are write_mac_scope's
            failed = native_app.main(["install"])
    except (Exception, SystemExit) as e:  # noqa: BLE001 - setup goes on without it
        failed = str(e) or type(e).__name__
    if not failed:
        return ""
    return "The Tacitus app is not on this Mac yet" + (f": {failed}." if isinstance(failed, str) else ".")


def write_mac_scope(picks: list, calendars: bool = True) -> tuple[bool, list[str]]:
    """Name the picked accounts of this Mac's Mail, their mailboxes and,
    with `calendars`, their calendars in the scope file
    (native_accounts.fill_scope). (True, what is read and what is not), or
    (False, why) when no picked account can be read, so that the choice of
    where the mail is read stays as it was."""
    if not _accounts().is_wired("mail", "macos"):
        return False, ["This Mac's Mail cannot be read yet. Pick another account."]
    import native_accounts as na
    wanted = {a for k, a in picks if k == "mac"}
    app = install_mac_app()
    helper = na.helper_for_services(timeout=MAC_APP_S)
    try:
        na.request_access(helper, seconds=MAC_ANSWER_S, contacts=False, calendar=calendars)
    except na.NativeError:
        pass  # with no answer the scope names no calendar, and the last step says what to run
    mail = Q.accounts_source().mac_read().get("mail") or {}
    listed = [a for a in mail.get("accounts") or [] if isinstance(a, dict)]
    said, picked = [app] if app else [], []
    for acct in listed:
        addresses = {str(a).strip().lower() for a in acct.get("addresses") or []}
        if acct.get("enabled") is False:
            continue
        if not addresses:
            said.append(f"{acct.get('name') or 'One account'} in Mail has no address, so it is not read.")
        elif addresses & wanted:
            picked.append(acct)
    try:
        out = na.fill_scope(picked, helper, listed=listed or None, calendars=calendars)
    except ValueError as e:
        return False, [f"Your choice was not saved. {e}"]
    unread = {a for x in out["left_out"] for a in x["addresses"]}
    missing = wanted - out["scope"].addresses() - unread
    why = na.fill_lines(out)
    if missing:
        why.append(f"Not found in Mail: {', '.join(sorted(missing))}. Open Mail, check that the account is there, "
                   "then try again.")
    if not wanted - missing - unread:
        return False, [*said, *why]
    others = [a.addresses[0] for a in out["scope"].accounts if not wanted & {x.lower() for x in a.addresses}]
    if others:
        why.append(f"Still on the list of what is read, though you did not pick it: {', '.join(others)}. To stop "
                   f"that, take it out of {na.scope_path()} (docs/macos-native-accounts.md, 'The scope file').")
    return True, [*said, *why, na.scope_line(out["scope"], calendars)]


def mac_reads() -> list[str]:
    """What the owner's copy of the choice reads on this Mac: mail, calendar."""
    doc = _accounts().owner_choice()[0] or {}
    return [k for k in ("mail", "calendar") if (doc.get(k) or {}).get("backend") == "macos"]


def off_mac_lines(before: list[str], mail: str, calendar: str) -> list[str]:
    """One sentence for what was read on this Mac (`before`) and now comes
    from `mail` and `calendar`, the accounts picked; [] when nothing moved."""
    now = {k: {"mail": mail, "calendar": calendar}[k] for k in before if k not in mac_reads()}
    if not now:
        return []
    source = f"from {next(iter(now.values()))}" if len(set(now.values())) == 1 else \
        " and ".join(f"from {v} ({k})" for k, v in now.items())
    return [f"Your {' and '.join(now)} {'come' if len(now) > 1 else 'comes'} {source} now, and no longer from "
            "this Mac. To go back: docs/macos-native-accounts.md, 'Read the mail on this Mac'."]


def write_gmail_choice(account: str, labels: bool | None = None,
                       calendar: str = "google") -> dict:
    """Mail from Gmail, the calendar from the same Google account, and no
    one else's free/busy read (there is no Microsoft account to ask): into
    ea-config.json, the resident's copy, and <private dir>/accounts.json,
    the copy owner processes read (preprocessor/accounts.py). The Google
    account also goes into scheduling-preferences.json's calendars, so its
    calendar counts toward free time and its sign-in is the one
    google_calendar_client.py --setup asks for. `labels`, the answer to
    gmail-labels when it was asked, goes into ea-config.json's mail block
    only: it shapes the sign-in line the setup page and the doctor print,
    and no sign-in reads it. Not asked, the same account keeps the answer
    it has. With `calendar` "graph" (an Outlook account
    picked beside the Gmail one) the calendar view and colleagues'
    free/busy are Outlook's, and the Gmail calendar counts beside them. A
    calendar read from this Mac stays so (kept_mac_calendar)."""
    account = account.strip().lower()
    mac = kept_mac_calendar()
    cal = {"backend": "google", "account": account} if calendar == "google" \
        else {"backend": "graph", "account": ""}
    choice = {"mail": {"backend": "gmail", "account": account}, "calendar": mac or cal}
    path = CONFIG_DIR / "ea-config.json"
    data = load_existing("ea-config.json") if present(path) else template_values("ea-config.json")
    had = data.get("mail") if isinstance(data.get("mail"), dict) else {}
    if labels is None and str(had.get("account") or "").strip().lower() == account:
        labels = had.get("labels")
    data.update({k: dict(v) for k, v in choice.items()})
    if data["calendar"]["backend"] == "graph":
        data["calendar"] = {"backend": "graph"}
    if isinstance(labels, bool):
        data["mail"]["labels"] = labels
    data["availability"] = {**(data.get("availability") if isinstance(data.get("availability"), dict)
                               else {}), "provider": "none" if calendar == "google" else "graph"}
    save_config("ea-config.json", data)
    save_owner_choice(choice)
    add_gmail_account_to_profile(account)
    prefs = load_existing(Q.SCHED_FILE)
    cals = prefs.get("calendars") if isinstance(prefs.get("calendars"), dict) else {}
    if not any(isinstance(c, dict) and str(c.get("email") or "").lower() == account
               for c in cals.values()):
        cals = {**cals, "gmail": {"type": "google_calendar_mcp", "email": account,
                                  "blocks_availability": True}}
        prefs["calendars"] = cals
        save_config(Q.SCHED_FILE, prefs)
    if mac:
        print(f"  Mail comes from {account}.")
    elif calendar == "google":
        print(f"  Mail and calendar come from {account}. Colleagues' free time is not read; "
              f"the people you invite pick from the times offered.")
    else:
        print(f"  Mail comes from {account}; your calendar and colleagues' free time from "
              f"Outlook, with the calendar of {account} beside it.")
    return data


def write_other_accounts(picks: list, gmail: str, mail_kind: str, mac_saved: bool = True) -> None:
    """The accounts picked beside the one whose mail is read: each Google
    account's calendar counts toward free time and its address is yours
    (gmail_accounts); an Outlook account or one of this Mac's that is not
    the work address is yours too (alt_emails), unless the Mac's choice was
    not saved (`mac_saved`). With the mail in Outlook and another account
    picked, or a choice an earlier setup recorded that read mail or the
    calendar elsewhere, or a record of that choice that cannot be read,
    Outlook's choice goes into both copies, so the
    owner's copy says which account's mail is read. A calendar read from
    this Mac stays so (kept_mac_calendar)."""
    src = Q.accounts_source()
    work = src.work_address(EA_DIR)
    for kind, addr in picks:
        if not addr or (mail_kind == "gmail" and kind == "gmail" and addr == gmail):
            continue
        if kind == "gmail":
            add_google_calendar(addr)
            add_gmail_account_to_profile(addr)
            print(f"  The calendar of {addr} counts toward your free time.")
        elif addr != work and (kind != "mac" or mac_saved):
            add_gmail_account_to_profile(addr, key="alt_emails")
    if mail_kind != "outlook":
        return
    rec, mac = src.recorded(EA_DIR), kept_mac_calendar()
    moved = any((rec.get(k) or {}).get("backend", "graph") != "graph"
                for k in ("mail", "calendar") if not (mac and k == "calendar"))
    # A record that cannot be read stops every read: write it new.
    if len(picks) > 1 or moved or _accounts().unreadable_line(owner=True):
        write_backend_choice({"mail": {"backend": "graph", "account": ""},
                              "calendar": mac or {"backend": "graph", "account": ""}}, "graph")


def auth_picks(values: dict) -> list[tuple[str, str]]:
    """The accounts picked, as (kind, address): the accounts answer, else
    (an answer from before the list) the mail-source answer's one account."""
    src = Q.accounts_source()
    if values.get("accounts"):
        return src.picks_of(values["accounts"])
    if values.get("mail-source") == "gmail":
        return [("gmail", str(values.get("gmail-account") or "").strip().lower())]
    return [("outlook", "")]


def gmail_sign_in(account: str, labels: bool = False) -> None:
    """The Gmail and Google Calendar sign-ins of one account, in this
    process (the terminal only). With `labels` the Gmail sign-in also asks
    to allow label changes, on the same Google screen."""
    secret_file = AUTH_DIR / "google_client_secret.json"
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "preprocessor"))
    import published_apps
    if not published_apps.google_client_source(secret_file):
        print(f"\n  Place your Google OAuth client secret at {secret_file} first")
        print("  (docs/SETUP.md 'Google OAuth app'), then run:")
        for cmd in gmail_sign_in_commands(account, labels):
            print(f"    {cmd}")
        return
    try:
        import gmail_client
        import google_calendar_client as gcal
        creds = gmail_client.authenticate_account(account, interactive=True, labels=labels)
        if creds:
            print(f"  {account}: signed in to Gmail"
                  + (", label changes allowed." if gmail_client.LABEL_SCOPE in (creds.scopes or [])
                     else "."))
        if gcal.authenticate_account(account, interactive=True):
            print(f"  {account}: signed in to Google Calendar.")
    except Exception as e:  # noqa: BLE001 - the sign-in prints its own cause
        print(f"  The Google sign-in failed: {e}")
        print("  Retry later:")
        for cmd in gmail_sign_in_commands(account, labels):
            print(f"    {cmd}")


WEB_SERVE_LINE = owner_steps.WEB_SERVE_LINE


def write_chat(values: dict, ctx: dict | None = None) -> dict | None:
    """The chat platform into ea-config.json's chat block: the web block
    for `web` (web_chat_block), the frontend for slack when the block
    names another now (frontend_now: with no file yet, the template's web
    chat, so a Slack choice is written). The hardening step copies the block into the
    owner-private chat.json, where the bot reads it, after each trusted
    value is typed back. Nothing in the reviewer mode, which has no chat (not asked)."""
    platform = values.get("chat-platform")
    if not platform:
        return None
    path = CONFIG_DIR / "ea-config.json"
    current = load_existing("ea-config.json").get("chat") if present(path) else None
    current = current if isinstance(current, dict) else {}
    block = None
    if platform == "web":
        block = web_chat_block(values.get("web-chat-host", ""), values.get("web-chat-login", ""),
                               current)
    elif frontend_now() != platform:
        block = {**json.loads(json.dumps(current)), "frontend": platform}
    if block is not None:
        write_chat_config(block)
    if platform == "web":
        web = block["web"]
        print(f"  The web chat: {web.get('public_url') or 'no address yet (add web.public_url)'}"
              f", served on 127.0.0.1:{web['port']}{web['base_path']}.")
        print("  The one root step publishes it on your tailnet. By hand, in a terminal of your own,")
        print("  once the bot runs:")
        print(f"    {WEB_SERVE_LINE}")
        print(f"  {owner_steps.WEB_SERVE_WHY[owner_steps.platform_name(sys.platform)]}")
        print("  The hardening step copies these settings into the owner-private chat.json")
        print("  once you type each one back (docs/SETUP.md 'Web chat').")
    else:
        print("  Slack: the tokens and ids come in the next phase (docs/SETUP.md 'Slack').")
    return block


SLACK_SECRETS = (("slack-bot-token", "SLACK_BOT_TOKEN"), ("slack-app-token", "SLACK_APP_TOKEN"))
SLACK_ENV = (("slack-channel-id", "EA_SLACK_CHANNEL_ID"),
             ("slack-channel-name-env", "EA_SLACK_CHANNEL_NAME"),
             ("slack-owner-id", "EA_SLACK_OWNER_ID"))


def write_auth(values: dict, ctx: dict, sign_in: bool = False) -> list[str]:
    """The Graph settings into ~/.ea/.env and the client secret into the
    owner-private secrets.env, never into ~/.ea (ea-bot space once the
    service account exists); the Slack ids into ~/.ea/.env (0640) and the
    Slack tokens into secrets.env. With `sign_in` (the terminal) it also
    signs in when the answers say now.

    The accounts picked decide what is written. Outlook alone: the Graph
    settings, as before the list. Gmail alone: the Gmail choice in place
    of the Graph settings. Both: the Graph settings and the choice in both
    copies (write_backend_choice), which names the account whose mail is
    read; each Google account's calendar counts toward free time, and the
    calendar view is Outlook's while an Outlook account is picked.

    Returns what the person must know about this Mac's mail and calendar,
    which the setup page shows. When no account of this Mac's Mail can be
    read, the page stays on the question (AnswerError, with nothing
    written) and the terminal says why and goes on."""
    AUTH_DIR.mkdir(parents=True, exist_ok=True)
    mac_calendar = kept_mac_calendar()
    if _accounts().unreadable_line(owner=True):
        print("  The file that says which mail and calendar are yours could not be read, so this setup "
              "writes it new."
              + (" If your calendar was the one on this Mac, choose it again after setup: "
                 "docs/macos-native-accounts.md, \"Read the calendars on this Mac\"."
                 if sys.platform == "darwin" else ""))
    picks = auth_picks(values)
    gmail_mail = values.get("mail-source") == "gmail"
    outlook = any(k == "outlook" for k, _a in picks)
    on_mac, mac_saved, told = mac_reads(), False, []

    def tell(lines) -> None:
        for line in lines:
            print(f"  {line}")
        told.extend(lines)
    if values.get("mail-source") == "mac":
        # The scope file first: a stop here leaves no backend without one.
        mac_saved, lines = write_mac_scope(picks, calendars=bool(mac_calendar) or not outlook)
        if not mac_saved and not sign_in:
            raise AnswerError({"accounts": " ".join(lines)})
        tell(lines + ([] if mac_saved else ["Where your mail is read stays as it was. Run setup again when "
                                            "this is put right."]))
    method = values.get("graph-auth-method") if outlook else None
    gmail = values["gmail-account"].strip().lower() if gmail_mail else ""
    if gmail_mail:
        # gmail-labels is in values only when it was asked: a new install
        # whose Google client may ask for the scope. Absent, the sign-in
        # asks for what it always has.
        asked = values.get("gmail-labels")
        labels = asked is True
        write_gmail_choice(gmail, asked if isinstance(asked, bool) else None,
                           calendar="graph" if outlook else "google")
        if sign_in and values.get("gmail-sign-in-now"):
            gmail_sign_in(gmail, labels)
        else:
            print("  Sign in later, in a terminal:")
            for cmd in gmail_sign_in_commands(gmail, labels):
                print(f"    {cmd}")
        if asked is False:
            print("  Label changes stay off: the mail tagger, the admissions filter and the "
                  "list digests read your mail and change nothing. To allow them later: "
                  f"python3 preprocessor/gmail_client.py setup --email {gmail} --labels")
    if outlook and method == "skip":
        print("  Skipped. You can authenticate later via:")
        print("    python3 preprocessor/graph_client.py")
    elif outlook:
        private_data: dict = {}
        if method == "published":
            # The project's app (docs/published-oauth-apps.md): no client id,
            # method or tenant of the user's own, and the profile's scopes
            # in the owner-private file.
            env_data = published_graph_env(ctx.get("profile"))
            private_data = published_graph_private(ctx.get("profile"),
                                                   ctx.get("recorded_drafting", True) is not False)
            merge_env_file(private_secrets_file(), private_data)
        else:
            env_data = {"GRAPH_AUTH_METHOD": method, "GRAPH_CLIENT_ID": values["graph-client-id"]}
        tenant = values.get("graph-tenant-id") or ""
        if tenant:
            env_data["GRAPH_AUTHORITY"] = f"https://login.microsoftonline.com/{tenant}"
        if method == "confidential":
            env_data["GRAPH_REDIRECT_URI"] = values["graph-redirect-uri"]
            secret = values["graph-client-secret"]
            merge_env_file(private_secrets_file(), {"GRAPH_CLIENT_SECRET": secret})
            if sign_in:
                os.environ["GRAPH_CLIENT_SECRET"] = secret
        merge_env_file(EA_DIR / ".env", env_data)
        if sign_in and values.get("graph-sign-in-now"):
            for k, v in {**env_data, **private_data}.items():
                os.environ[k] = v  # so the in-process sign-in picks them up
            graph_sign_in(method)
        else:
            print("  Config saved. Sign in later with:")
            print("    python3 preprocessor/graph_client.py")
    if mac_saved:
        write_backend_choice({"mail": {"backend": "macos", "account": ""},
                              "calendar": mac_calendar
                              or {"backend": "graph" if outlook else "macos", "account": ""}},
                             "graph" if outlook else "none")
    elif values.get("mail-source") != "mac" and any(k == "mac" for k, _a in picks):
        tell(["Not read: " + ", ".join(a for k, a in picks if k == "mac")
              + ". This Mac's Mail is read only when it is the account that holds your mail."])
    write_other_accounts(picks, gmail, values.get("mail-source") or "outlook", mac_saved)
    if mac_calendar:
        tell(["Your calendar is still read from Calendar on this Mac. To change that: "
              "docs/macos-native-accounts.md, 'To go back'."])
    tell(off_mac_lines(on_mac, gmail or "Outlook", "Outlook" if outlook or not gmail else gmail))

    if sign_in and outlook and not gmail_mail:
        if values.get("google-calendar-now"):
            google_sign_in()
        else:
            print("  Skipped.")

    if not has_chat(ctx):
        return told  # no chat platform in the reviewer mode: no chat credentials to ask
    if ctx.get("chat") == "web":
        print("\n  --- Web chat ---\n")
        print("  The web chat needs no token: the bot serves it and writes its own pairing")
        print("  token beside its store in the owner-private directory.")
        return told
    # The tokens go in the owner-private secrets.env; the ids in ~/.ea/.env
    # (mode 640, non-secret), as docs/SETUP.md 'The Slack environment files' says.
    secrets = {name: values[key] for key, name in SLACK_SECRETS
               if values.get(key, "skip") != "skip"}
    env_data = {name: values[key] for key, name in SLACK_ENV
                if values.get(key, "skip") != "skip"}
    if secrets:
        merge_env_file(private_secrets_file(), secrets)
    if env_data:
        merge_env_file(EA_DIR / ".env", env_data, mode=0o640)
    return told


def write_sorting(values: dict, ctx: dict) -> None:
    """The answer as mail_tagger.enabled in ea-config.json; the file's other
    keys stay. The schedule carries the job while it is true
    (install_plan.py). Not asked, nothing is written."""
    on = values.get("mail-sorting")
    if not isinstance(on, bool):
        return
    path = CONFIG_DIR / "ea-config.json"
    data = load_existing("ea-config.json") if present(path) else template_values("ea-config.json")
    kept = data.get("mail_tagger") if isinstance(data.get("mail_tagger"), dict) else {}
    data["mail_tagger"] = {**kept, "enabled": on}
    save_config("ea-config.json", data)
    if ctx.get("sorting_scheduled") and (on or ctx["sorting_default"]):
        print(("  To start it now: " if on else "  It has stopped. To take it off the schedule too: ")
              + "./scripts/install/setup.sh --install-cron, or in Docker: docker compose restart scheduler.")


def write_drive(values: dict, ctx: dict, sign_in: bool = False) -> dict:
    """The accounts the Drive reader signs in, as `drive_accounts` in
    user-profile.json; the file's other keys stay. With `sign_in` (the
    terminal) and the answer yes, each account signs in now."""
    accounts = [a.strip().lower() for a in values.get("drive-accounts") or [] if a.strip()]
    kept = load_existing(Q.PROFILE_FILE) if present(CONFIG_DIR / Q.PROFILE_FILE) else {}
    merged = dict(kept)
    merged["drive_accounts"] = accounts
    save_config(Q.PROFILE_FILE, merged)
    if not accounts:
        print(f"  No Drive accounts: {Q.assistant_name()} asks you to paste a Google Doc's text instead.")
    elif sign_in and values.get("google-drive-now"):
        drive_sign_in(accounts)
    else:
        print("  Sign each account in later, in a terminal:")
        for acct in accounts:
            print(f"    python3 preprocessor/drive_client.py setup --email {acct}")
    return merged


def drive_sign_in(accounts: list[str]) -> None:
    """The Drive sign-in of each account, in this process (the terminal only)."""
    secret_file = AUTH_DIR / "google_client_secret.json"
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "preprocessor"))
    import published_apps
    if not published_apps.google_client_source(secret_file):
        print(f"\n  Place your Google OAuth client secret at {secret_file} first")
        print("  (docs/SETUP.md 'Google OAuth app'), then run for each account:")
        for acct in accounts:
            print(f"    python3 preprocessor/drive_client.py setup --email {acct}")
        return
    import drive_client
    # The reader takes its paths from EA_DIR at import; --ea-dir moves them.
    drive_client.EA_DIR, drive_client.AUTH_DIR = EA_DIR, AUTH_DIR
    drive_client.CLIENT_SECRET_FILE = secret_file
    for acct in accounts:
        try:
            if drive_client.authenticate_account(acct, interactive=True):
                print(f"  {acct}: signed in for Google Drive, read only.")
        except Exception as e:  # noqa: BLE001 - the sign-in prints its own cause
            print(f"  {acct}: the Drive sign-in failed: {e}")
            print(f"  Retry later: python3 preprocessor/drive_client.py setup --email {acct}")
    result = drive_client.check_accounts()
    for row in result.get("accounts") or []:
        mark = "ok" if row.get("ok") else f"FAIL: {row.get('message')} ({row.get('fix')})"
        print(f"  Drive check, {row['account']}: {mark}")


def write_reimbursement(values: dict, ctx: dict | None = None) -> dict | None:
    """reimbursement-config.json, when the answers turn it on."""
    if not values["reimbursement-configure"]:
        print("  Skipped.")
        return None
    config = {
        "submitter": {
            "first_name": values["reimbursement-first-name"],
            "last_name": values["reimbursement-last-name"],
            "email": values["reimbursement-email"],
            "affiliation": values["reimbursement-affiliation"],
        },
        "form_url": values["reimbursement-form-url"],
        "receipts_dir": str(EA_DIR / "receipts"),
    }
    save_config("reimbursement-config.json", config)
    return config


def write_vip(values: dict, ctx: dict | None = None) -> list[str]:
    """vip_senders.txt: the addresses already there and the new ones."""
    vip_path = CONFIG_DIR / "vip_senders.txt"
    existing = read_vips()
    addresses = values["vip-addresses"]
    if not (addresses or existing):
        print(f"  No VIPs configured. {Q.assistant_name()} learns them over time.")
        return []
    all_vips = sorted(set(existing + addresses))
    lines = [
        "# VIP senders -- one email per line.",
        "# These contacts get priority alerts and extended scheduling hours.",
        "# The EA adds entries when you say 'this person is very important' in Slack.",
        "",
    ] + all_vips
    text = "\n".join(lines) + "\n"
    if not write_as_resident(vip_path, text):
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        vip_path.write_text(text)
    print(f"  -> Saved {vip_path} ({len(all_vips)} VIPs)")
    return all_vips


# push_notify's problem lines start with the setting they name.
PUSH_KEYS = (("ntfy_url", "push-ntfy-url"), ("topic", "push-topic"), ("click", "push-click"))


def write_push(values: dict, ctx: dict | None = None) -> dict | None:
    """The ntfy push for an install with no chat platform (preprocessor/
    push_notify.py): the settings go in the owner-private push.json,
    never in ea-config.json, so the EA cannot choose where reports go.
    push_notify.problems checks them; AnswerError names what it refused."""
    if not values["push-configure"]:
        print("  Skipped. docs/SETUP.md 'Phone push' says how to add it later.")
        return None
    settings = {
        "ntfy_url": values["push-ntfy-url"],
        "topic": values["push-topic"],
        "include_text": values["push-include-text"],
    }
    if values.get("push-click"):
        settings["click"] = values["push-click"]

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "preprocessor"))
    import push_notify
    bad = push_notify.problems(settings)
    if bad:
        errors: dict = {}
        for line in bad:
            key = next((k for word, k in PUSH_KEYS if line.startswith(word)), "_phase")
            errors[key] = f"{errors[key]} {line}" if key in errors else line
        raise AnswerError(errors)
    for line in push_notify.warnings(settings):
        print(f"  note: {line}")

    priv = private_dir()
    priv.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = priv / push_notify.SETTINGS_FILE
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(settings, indent=2) + "\n")
    os.chmod(path, 0o600)
    print(f"  -> Saved {path}")
    print("  python3 preprocessor/push_notify.py test sends one push.")
    return settings


# The file (and key) each phase with no first-run question writes. Until
# setup writes the phase, the shipped template is there; the first run then
# writes the phase's question defaults, the values Enter on each question
# gives, and leaves a file anyone has written since alone. The other later
# phases (drive, reimbursement, VIP senders, phone push, writing style)
# write nothing on their defaults.
LATER_TARGETS = {"inbox": ("preprocessor-config.json", None),
                 "autonomy": (Q.AUTONOMY_FILE, None),
                 "groups": ("group-senders.json", None),
                 "deadlines": ("deadline-senders.json", None),
                 "style": (Q.SCHED_FILE, "response_style")}


def untouched(pid: str) -> bool:
    """True when a later phase's target is absent or still the template's."""
    name, key = LATER_TARGETS[pid]
    if not present(CONFIG_DIR / name):
        return True
    now, tpl = load_existing(name), template_values(name)
    if key:
        return now.get(key) in (None, {}, tpl.get(key))
    return now == tpl


def write_later_defaults(ctx: dict, skip=(), inbox: dict | None = None) -> list[str]:
    """Write the question defaults of each phase the first run leaves for
    later and nothing has written yet (`skip`: phases answered in this
    run; `inbox`: the inbox phase's result when it was one of them).
    Returns the phases written."""
    written: list[str] = []
    for pid in Q.web_phases():
        if pid in skip or pid not in LATER_TARGETS or Q.first_run_phase(pid, "web") \
                or not untouched(pid):
            continue
        values, errors = Q.resolve(pid, {}, ctx, "web")
        if errors:
            continue
        result = apply_phase(pid, values, ctx, inbox)
        if pid == "inbox":
            inbox = result
        written.append(pid)
    return written


def apply_phase(pid: str, values: dict, ctx: dict, inbox: dict | None = None):
    """Write one phase's checked answers: the setup page's way in to the
    writers the terminal phases call. `inbox` is the inbox phase's
    result, when the autonomy phase follows it."""
    if pid == "autonomy":
        archive = inbox["archive_completes"] if inbox else archive_default()
        return write_autonomy(values, ctx, archive)
    if pid == "state":
        make_tree()
        return write_state()
    writer = {
        "profile": write_profile, "identity": write_identity,
        "scheduling": write_scheduling, "inbox": write_inbox,
        "groups": write_groups, "deadlines": write_deadlines, "style": write_style,
        "chat": write_chat, "auth": write_auth, "sorting": write_sorting, "drive": write_drive,
        "reimbursement": write_reimbursement, "vip": write_vip,
        "push": write_push,
    }[pid]
    return writer(values, ctx)


# ---------------------------------------------------------------------------
# The phases at the terminal: header, notes, questions, writer
# ---------------------------------------------------------------------------

def phase_profile(ctx: dict) -> dict:
    """The install profile and the README notice (setup.sh records the
    same two; /setup and the setup page ask them first)."""
    print_intro("profile", ctx)
    if ctx.get("acknowledged"):
        print(f"  The notice was accepted on {ctx.get('acknowledged_on')}.\n")
    return write_profile(ask_phase("profile", ctx), ctx)


def phase_identity(ctx: dict) -> dict:
    """Collect user identity and profile information; the phases after it
    read the work-kind answer, the pack, from `ctx`."""
    print_intro("identity", ctx)
    values = ask_phase("identity", ctx)
    if values.get("work-kind"):
        ctx["pack"] = values["work-kind"]
    return write_identity(values, ctx)


def phase_scheduling(ctx: dict) -> dict:
    """Collect scheduling preferences."""
    print_intro("scheduling", ctx)
    return write_scheduling(ask_phase("scheduling", ctx), ctx)


def phase_inbox(ctx: dict) -> dict:
    """Configure inbox management philosophy."""
    print_intro("inbox", ctx)
    return write_inbox(ask_phase("inbox", ctx), ctx)


def phase_autonomy(ctx: dict, inbox_config: dict | None = None) -> dict:
    """Configure autonomy tiers."""
    print_intro("autonomy", ctx)
    return apply_phase("autonomy", ask_phase("autonomy", ctx), ctx, inbox_config)


def phase_groups(ctx: dict) -> dict:
    """Configure group email lists for noisy thread detection."""
    print_intro("groups", ctx)
    return write_groups(ask_phase("groups", ctx), ctx)


def phase_deadlines(ctx: dict) -> dict:
    """Configure deadline sender domain categories."""
    print_intro("deadlines", ctx)
    return write_deadlines(ask_phase("deadlines", ctx), ctx)


def phase_response_style(ctx: dict) -> dict:
    """Configure default response styles."""
    print_intro("style", ctx)
    return write_style(ask_phase("style", ctx), ctx)


def phase_chat(ctx: dict) -> dict:
    """The chat platform (the assistant and collaborator modes); the phases after it
    read the choice from `ctx`."""
    print_intro("chat", ctx)
    values = ask_phase("chat", ctx)
    write_chat(values, ctx)
    if values.get("chat-platform"):
        ctx["chat"] = values["chat-platform"]
    if values.get("chat-platform") == "slack":
        # Slack's two packages are not in requirements.txt (a web chat
        # install never imports them): install them now, so the bot the
        # root step starts finds them. Nothing happens when they are there.
        install_plan.ensure_slack()
    return values


def phase_auth(ctx: dict):
    """The accounts list, then the questions of each kind of account picked,
    then the sign-ins. An answers file that names the mail the way setup
    asked it before the list (mail-source, gmail-account) is read as the
    same picks (setup_questions.upgrade_answers)."""
    global ANSWERS
    if ANSWERS is not None:
        ANSWERS = Q.upgrade_answers(ANSWERS, ctx)
    print_intro("auth", ctx)
    write_auth(ask_phase("auth", ctx), ctx, sign_in=True)


def phase_sorting(ctx: dict) -> None:
    """Whether new mail is sorted. The accounts phase may have just written
    which mailbox is read, so the facts are read again. Where sorting
    cannot work, one line says why."""
    ctx.update(sorting_facts(load_existing("ea-config.json")))
    if ctx["sorting_why"]:
        print(f"  Mail sorting: {ctx['sorting_why']}")
    if ctx["sorting_ask"]:
        print_intro("sorting", ctx)
        write_sorting(ask_phase("sorting", ctx), ctx)


def phase_drive(ctx: dict):
    """The Google accounts the Drive reader may use, and their sign-in."""
    print_intro("drive", ctx)
    return write_drive(ask_phase("drive", ctx), ctx, sign_in=True)


# ---------------------------------------------------------------------------
# Phase 9: Writing Style Detection (Deep)
# ---------------------------------------------------------------------------

def analyze_writing_style_deep(sent: list, min_contact_emails: int = 2) -> dict:
    """
    Enhanced writing style analysis for initialization.

    Differences from the runtime analyze_writing_style() in preprocess.py:
    - Scans more sent mail (caller provides 90-day window)
    - Lower per-contact threshold (2 emails instead of 3)
    - Additional metrics: exclamation frequency, per-domain tone
    - Outputs a baseline file for long-term reference
    """
    GREETING_PATTERNS = [
        (r"^Hey (\w+)", "Hey {name},"),
        (r"^Hi (\w+)", "Hi {name},"),
        (r"^Hello (\w+)", "Hello {name},"),
        (r"^Dear (\w+)", "Dear {name},"),
        (r"^Good (?:morning|afternoon|evening)", "Good {time},"),
    ]
    CLOSING_PATTERNS = [
        "best", "cheers", "thanks", "thank you", "regards",
        "sincerely", "all the best", "take care", "warmly",
    ]

    contact_data = defaultdict(lambda: {
        "greetings": [], "closings": [], "lengths": [],
        "has_contractions": 0, "has_exclamation": 0, "count": 0,
    })
    domain_data = defaultdict(lambda: {
        "has_contractions": 0, "has_exclamation": 0, "count": 0,
    })
    all_greetings = []
    all_closings = []
    all_lengths = []
    contraction_count = 0
    exclamation_count = 0
    total_count = 0

    total = len(sent)
    for i, m in enumerate(sent):
        if i % 50 == 0 and total > 50:
            pct = int(i / total * 100)
            print(f"  Analyzing... {pct}% ({i}/{total})", end="\r")

        preview = m.get("bodyPreview", "").strip()
        if not preview or len(preview) < 20:
            continue

        to_list = m.get("toRecipients", [])
        if not to_list:
            continue
        recip_addr = to_list[0].get("emailAddress", {}).get("address", "").lower()
        domain = recip_addr.split("@")[-1] if "@" in recip_addr else ""

        total_count += 1
        word_count = len(preview.split())
        all_lengths.append(word_count)

        cd = contact_data[recip_addr]
        cd["count"] += 1
        cd["lengths"].append(word_count)

        dd = domain_data[domain]
        dd["count"] += 1

        # Detect greeting
        first_line = preview.split("\n")[0].strip().rstrip(",")
        for pat, fmt in GREETING_PATTERNS:
            if re.match(pat, first_line, re.IGNORECASE):
                all_greetings.append(fmt)
                cd["greetings"].append(fmt)
                break

        # Detect closing
        lines = [l.strip() for l in preview.split("\n") if l.strip()]
        for line in lines[-3:]:
            line_lower = line.rstrip(",.!").lower()
            for closing in CLOSING_PATTERNS:
                if line_lower == closing or line_lower.startswith(closing + ","):
                    all_closings.append(closing.title())
                    cd["closings"].append(closing.title())
                    break

        # Formality markers
        has_contraction = bool(re.search(
            r"\b(don't|can't|won't|wouldn't|shouldn't|couldn't|isn't|aren't|"
            r"I'm|I'll|I've|it's|that's|there's|we're|they're)\b",
            preview, re.IGNORECASE,
        ))
        if has_contraction:
            contraction_count += 1
            cd["has_contractions"] += 1
            dd["has_contractions"] += 1

        if "!" in preview:
            exclamation_count += 1
            cd["has_exclamation"] += 1
            dd["has_exclamation"] += 1

    if total > 50:
        print(f"  Analyzing... 100% ({total}/{total})    ")

    if total_count == 0:
        print("  No sent emails found to analyze.")
        return {}

    def most_common(lst):
        if not lst:
            return None
        counts = defaultdict(int)
        for item in lst:
            counts[item] += 1
        return max(counts, key=counts.get)

    def tone_from_rate(contraction_rate):
        if contraction_rate > 0.5:
            return "casual"
        elif contraction_rate > 0.2:
            return "casual-professional"
        return "formal"

    avg_len = sum(all_lengths) // len(all_lengths) if all_lengths else 80

    # Per-contact profiles
    per_contact = {}
    for addr, cd in contact_data.items():
        if cd["count"] < min_contact_emails:
            continue
        avg_contact_len = sum(cd["lengths"]) // len(cd["lengths"])
        contraction_rate = cd["has_contractions"] / cd["count"]
        per_contact[addr] = {
            "greeting": most_common(cd["greetings"]),
            "closing": most_common(cd["closings"]),
            "avg_length": avg_contact_len,
            "sample_count": cd["count"],
            "tone": tone_from_rate(contraction_rate),
        }

    # Per-domain tone
    per_domain_tone = {}
    for domain, dd in domain_data.items():
        if dd["count"] < 3:
            continue
        rate = dd["has_contractions"] / dd["count"]
        per_domain_tone[domain] = tone_from_rate(rate)

    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sample_size": total_count,
        "sample_window_days": 90,
        "default_greeting": most_common(all_greetings) or "Hi {name},",
        "default_closing": most_common(all_closings) or "Best,",
        "avg_length_words": avg_len,
        "uses_contractions": contraction_count > total_count * 0.3,
        "uses_exclamations": exclamation_count > total_count * 0.3,
        "per_contact": per_contact,
        "per_domain_tone": per_domain_tone,
    }

    return result


def phase_tone(out: Path | None = None, ctx: dict | None = None):
    """Run deep writing style analysis on sent mail.

    `out` takes the baseline JSON instead of the config dir: the caller that
    holds the mail token is not the user who writes ea-bot's config, so it
    computes here and hands the file to that user."""
    ctx = ctx or {}
    print_intro("tone", ctx)

    if not ask_phase("tone", ctx)["style-analysis-now"]:
        print("  Skipped. You can run this later:")
        print("    python3 scripts/install/user_init.py --style-only")
        return

    print("\n  Fetching sent mail (last 90 days)...")
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "preprocessor"))
        import accounts
        graph = accounts.mail()
        sent = graph.get_sent(days_back=90)
        # Cap at 500 messages
        if len(sent) > 500:
            print(f"  Found {len(sent)} sent emails. Analyzing first 500.")
            sent = sent[:500]
        else:
            print(f"  Found {len(sent)} sent emails.")

        result = analyze_writing_style_deep(sent)
        if result and out is not None:
            fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps(result, indent=2) + "\n")
            print(f"  -> Wrote {out}")
        elif result:
            save_config("writing-style-baseline.json", result)
        if result:
            print(f"\n  Style profile:")
            print(f"    Default greeting: {result.get('default_greeting')}")
            print(f"    Default closing:  {result.get('default_closing')}")
            print(f"    Avg email length: {result.get('avg_length_words')} words")
            print(f"    Uses contractions: {result.get('uses_contractions')}")
            print(f"    Per-contact profiles: {len(result.get('per_contact', {}))}")
            print(f"    Per-domain tones: {len(result.get('per_domain_tone', {}))}")
    except Exception as e:
        print(f"  Failed to analyze writing style: {e}")
        print("  Make sure Graph API is authenticated first (Phase 8).")
        print("  You can re-run: python3 scripts/install/user_init.py --style-only")


# ---------------------------------------------------------------------------
# Phases 10-12: reimbursement, VIP senders, phone push
# ---------------------------------------------------------------------------

def phase_reimbursement(ctx: dict):
    """Configure reimbursement settings."""
    print_intro("reimbursement", ctx)
    write_reimbursement(ask_phase("reimbursement", ctx), ctx)


def phase_vip(ctx: dict):
    """Seed VIP senders list."""
    print_intro("vip", ctx)
    existing = read_vips()
    if existing:
        print(f"  Current VIPs: {', '.join(existing)}\n")
    write_vip(ask_phase("vip", ctx), ctx)


def phase_push(ctx: dict):
    """The ntfy push for an install with no chat platform."""
    print_intro("push", ctx)
    try:
        write_push(ask_phase("push", ctx), ctx)
    except AnswerError as e:
        for line in e.errors.values():
            print(f"  {line}")
        raise SystemExit("  push.json not written: fix the values above and run "
                         "python3 scripts/install/user_init.py --phase push again")


# ---------------------------------------------------------------------------
# Phase 13: Initialize State Files
# Phase 11a: First-week preferences
# ---------------------------------------------------------------------------

def phase_preferences():
    """Ask the first-week question bank in one sitting and record each
    non-empty answer as a standing rule in the user's own words
    (preprocessor/onboarding.py). An empty answer leaves the question for
    a later `onboarding.py ask` or the morning briefing."""
    section_header("Phase 11a: First-Week Preferences")

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "preprocessor"))
    import onboarding

    questions = onboarding.remaining_questions(ea_dir=EA_DIR)
    if not questions:
        print("  Every question is answered or skipped.")
        return

    print("  Each answer becomes a standing rule, in your words, in")
    print("  config/preferences.json; the briefings and drafts follow it.")
    print("  Press Enter to leave a question for later.\n")

    recorded = 0
    for q in questions:
        print(f"  {q['question']}")
        print(f"    Why: {q['why']}")
        print(f"    Example: {q['example']}")
        answer = prompt(f"  [{q['id']}]")
        if not answer:
            continue
        try:
            rule = onboarding.record_answer(q["id"], answer, ea_dir=EA_DIR)["rule"]
        except onboarding.Staged:
            # A privacy answer: only the owner's process records it.
            print("    -> Not recorded: run setup as the owner, or answer it in chat.")
            continue
        print(f"    -> Recorded {rule['id']}")
        recorded += 1
        print()

    left = len(questions) - recorded
    print(f"\n  Recorded {recorded} rule(s). {left} question(s) left for")
    print("  `python3 preprocessor/onboarding.py ask --count 3` or the morning briefing.")


# ---------------------------------------------------------------------------
# Phase 12: Initialize State Files
# ---------------------------------------------------------------------------

def phase_state():
    """Create empty state files."""
    section_header("Phase 13: Initializing State Files")
    write_state()


def write_state() -> int:
    """The empty state files a new install needs; one already there is
    kept. Returns how many it created."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)

    state_files = {
        "obligations-ledger.json": "[]",
        "seen-messages.json": "[]",
        "seen-conversations.json": "{}",
        "surfaced-responses.json": "{}",
        "scheduled-sends.json": "[]",
        "snoozed-messages.json": "[]",
    }

    created = 0
    for filename, content in state_files.items():
        path = STATE_DIR / filename
        if not path.exists():
            path.write_text(content)
            created += 1

    print(f"  Initialized {created} state files in {STATE_DIR}")
    if created < len(state_files):
        print(f"  ({len(state_files) - created} already existed, not overwritten)")
    return created


# ---------------------------------------------------------------------------
# Phase 14: Summary
# ---------------------------------------------------------------------------

def graph_env() -> dict:
    """The Outlook sign-in keys of ~/.ea/.env, read as data: the ones the
    setup page reads to pick the sign-in step."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "preprocessor"))
    import owner_trust
    return owner_trust.read_env_values(EA_DIR / ".env", ("GRAPH_AUTH_METHOD", "GRAPH_CLIENT_ID"))


def next_steps_text(ctx: dict, platform: str = sys.platform) -> str:
    """The steps left after the questions, the list the setup page ends
    with (owner_steps.page_steps), as text: for this install's mode,
    platform, chat platform, mail, Drive accounts and Outlook sign-in."""
    return owner_steps.render_page(owner_steps.page_steps(ctx, platform, graph_env()))


def phase_summary(ctx: dict | None = None):
    """The config files written, then the steps left (next_steps_text);
    `ctx` is read from the files now when not given."""
    section_header("The questions are done")

    print(f"  EA directory: {EA_DIR}\n")
    print("  Config files:")
    for f in sorted(CONFIG_DIR.iterdir()) if CONFIG_DIR.is_dir() else []:
        print(f"    {f.name}")
    print()
    print(next_steps_text(ctx if ctx is not None else context()))
    print()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    global ANSWERS, FIRST_RUN_ONLY
    FIRST_RUN_ONLY = False

    parser = argparse.ArgumentParser(
        description=f"{product_name.product_name()} user initialization",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--ea-dir", type=str, default=None,
        help="Override EA directory (default: ~/.ea or $EA_DIR)",
    )
    parser.add_argument(
        "--update", action="store_true",
        help="Re-run on existing config, showing current values as defaults (every question)",
    )
    parser.add_argument(
        "--all", action="store_true",
        help="Ask every question, not only the first-run ones (the later ones keep "
             "their defaults otherwise and are asked later)",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="Overwrite existing config without prompting",
    )
    parser.add_argument(
        "--style-only", action="store_true",
        help="Only run writing style detection (Phase 9)",
    )
    parser.add_argument(
        "--phase", type=str, choices=ALL_PHASES,
        help="Run a single phase",
    )
    parser.add_argument(
        "--out", type=Path, default=None, metavar="FILE",
        help="With --phase tone or --style-only: write the style baseline to FILE "
             "(mode 0600) instead of the config dir",
    )
    parser.add_argument(
        "--answers", type=str, default=None, metavar="FILE",
        help="JSON file of answers by prompt key; no prompt reads the terminal "
             "(tests/install/answers-reviewer.json is a complete example)",
    )
    parser.add_argument(
        "--chat", choices=["web", "slack"], default=None,
        help=f"Chat platform {Q.assistant_name()} talks to you on: web (the chat the bot serves "
             "itself, recommended) or slack (default: the chat block in "
             "ea-config.json, else the chat phase asks)",
    )
    parser.add_argument("--web-host", default="",
                        help="This machine's tailnet name, for the web chat's public_url "
                             "(with --chat web)")
    parser.add_argument("--web-login", default="",
                        help="Your Tailscale login, the web chat's owner (with --chat web)")
    args = parser.parse_args()
    ANSWERS = None
    if args.answers:
        try:
            loaded = json.loads(Path(args.answers).read_text())
        except (OSError, ValueError) as e:
            parser.error(f"--answers {args.answers}: {e}")
        if not isinstance(loaded, dict):
            parser.error(f"--answers {args.answers}: not a JSON object")
        ANSWERS = old_profile_answers(loaded)
        ANSWERS_USED.clear()
    if (args.web_host or args.web_login) and args.chat != "web":
        parser.error("--web-host and --web-login go with --chat web")
    host_q, login_q = (next(q for q in Q.phase("chat")["questions"] if q["key"] == k)
                       for k in ("web-chat-host", "web-chat-login"))
    for flag, q, value in (("--web-host", host_q, args.web_host),
                           ("--web-login", login_q, args.web_login)):
        err = Q.problem(q, value.strip())
        if err:
            parser.error(f"{flag}: {err}")

    # Override EA_DIR if specified
    use_ea_dir(args.ea_dir or EA_DIR)
    check_settings_readable()

    # Safety check
    profile_path = CONFIG_DIR / "user-profile.json"
    if present(profile_path) and not args.update and not args.force and not args.style_only and not args.phase:
        print(f"ERROR: A configuration already exists at {EA_DIR}/")
        print()
        print("  To update the existing configuration:  python3 scripts/install/user_init.py --update")
        print("  To overwrite without prompting:        python3 scripts/install/user_init.py --force")
        print("  To set up another install for a different user:")
        print(f"    EA_DIR=/path/to/new/.ea python3 scripts/install/user_init.py")
        sys.exit(1)

    block = chat_block(args.chat, args.web_host, args.web_login)
    if block:
        write_chat_config(block)
    if args.chat == "slack":
        install_plan.ensure_slack()

    # Style-only mode
    if args.out is not None and not (args.style_only or args.phase == "tone"):
        parser.error("--out goes with --phase tone or --style-only")
    if args.style_only:
        phase_tone(args.out)
        return

    # Single phase mode: the existing config gives the defaults and the
    # keys a phase does not ask about.
    if args.phase:
        ctx = context(args.chat)
        phase_map = {
            "profile": lambda: phase_profile(ctx),
            "identity": lambda: phase_identity(ctx),
            "scheduling": lambda: phase_scheduling(ctx),
            "inbox": lambda: phase_inbox(ctx),
            "autonomy": lambda: phase_autonomy(ctx),
            "groups": lambda: phase_groups(ctx),
            "deadlines": lambda: phase_deadlines(ctx),
            "style": lambda: phase_response_style(ctx),
            "chat": lambda: phase_chat(ctx),
            "auth": lambda: phase_auth(ctx),
            "sorting": lambda: phase_sorting(ctx),
            "drive": lambda: phase_drive(ctx),
            "tone": lambda: phase_tone(args.out, ctx),
            "reimbursement": lambda: phase_reimbursement(ctx),
            "vip": lambda: phase_vip(ctx),
            "push": lambda: phase_push(ctx),
            "preferences": phase_preferences,
            "state": phase_state,
            "summary": lambda: phase_summary(ctx),
        }
        phase_map[args.phase]()
        return

    # Full setup
    print()
    print("=" * 60)
    print(f"  {product_name.product_name()}: user initialization")
    print("=" * 60)
    print()
    print(f"  EA directory: {EA_DIR}")
    print()
    print("  This wizard walks you through the configuration.")
    print("  Each section explains what it controls and why it matters.")
    print("  Press Enter to accept defaults shown in [brackets].")
    print()

    make_tree()

    # The existing configs give the defaults only with --update.
    ctx = context(args.chat, load=args.update)

    # An answers file is a scripted run of every question it gives.
    FIRST_RUN_ONLY = not (args.all or args.update or args.answers)
    if FIRST_RUN_ONLY:
        # The first run: the questions the install cannot work without.
        # Every other one keeps its default and is asked later.
        print("  These are the first-run questions. The rest keep their defaults; each is")
        print("  asked later, and `user_init.py --all` asks them all now.\n")
        phase_identity(ctx)
        phase_scheduling(ctx)
        phase_chat(ctx)
        phase_auth(ctx)
        phase_sorting(ctx)
        written = write_later_defaults(ctx)
        if written:
            print(f"  Defaults written for: {', '.join(written)}.")
        print("  More questions: python3 scripts/install/user_init.py --all")
        print("  Your writing style: python3 scripts/install/user_init.py --style-only\n")
    else:
        phase_identity(ctx)
        phase_scheduling(ctx)
        inbox_config = phase_inbox(ctx)
        phase_autonomy(ctx, inbox_config)
        phase_groups(ctx)
        phase_deadlines(ctx)
        phase_response_style(ctx)
        phase_chat(ctx)
        phase_auth(ctx)
        phase_sorting(ctx)
        phase_drive(ctx)
        phase_tone(ctx=ctx)
        phase_reimbursement(ctx)
        phase_vip(ctx)
        phase_push(ctx)
    if prompt_yn("Answer the first-week preference questions now?", default=False):
        phase_preferences()
    else:
        print("  Later: python3 scripts/install/user_init.py --phase preferences, or one a day in chat.")
    phase_state()
    # The steps left follow what the questions wrote, read again now.
    phase_summary(context(args.chat))
    if ANSWERS is not None:
        unused = sorted(k for k in set(ANSWERS) - ANSWERS_USED if not k.startswith("_"))
        if unused:
            print(f"  note: answers never asked for in this run: {', '.join(unused)}")


if __name__ == "__main__":
    main()
