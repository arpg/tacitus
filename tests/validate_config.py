#!/usr/bin/env python3
"""
Validate EA configuration files.
Checks that required fields exist and aren't placeholders.

Usage:
    python3 tests/validate_config.py           # check $EA_DIR/config/ (default ~/.ea)
    python3 tests/validate_config.py --ci      # check config/ templates (CI mode)
"""
import json
import os
import sys
from pathlib import Path

# --ci or CI=1: both mean "templates only, never read live ~/.ea".
CI_MODE = "--ci" in sys.argv or os.environ.get("CI") == "1"
# The EA tree to check: EA_DIR (ea-doctor.py names the one it checks), else ~/.ea.
EA_DIR = Path(os.environ.get("EA_DIR") or Path.home() / ".ea")
CONFIG_DIR = Path("config") if CI_MODE else EA_DIR / "config"

PASS = 0
FAIL = 0

PLACEHOLDER_VALUES = {
    "Your Name", "Your First Name", "Your Last Name",
    "you@example.edu", "you@gmail.com",
    "ai-assistant-yourname", "", "CYOUR_CHANNEL_ID",
}


def green(msg):
    global PASS
    print(f"  \033[32mPASS\033[0m {msg}")
    PASS += 1


def red(msg):
    global FAIL
    print(f"  \033[31mFAIL\033[0m {msg}")
    FAIL += 1


def check_json(path, required_keys, placeholder_ok=False, later=(), off_when_all_placeholders=False):
    """Check a JSON file exists, parses, and has required keys.

    A key in `later` may be empty: setup asks it after the first run
    (setup_questions.LATER), so an empty value is not yet a fault; a
    placeholder text still fails. With `off_when_all_placeholders` a file
    whose required keys all hold placeholders is a feature setup left off,
    and passes; one real value among them makes the rest required."""
    if not path.exists():
        red(f"{path.name} not found at {path}")
        return None
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError as e:
        red(f"{path.name} invalid JSON: {e}")
        return None
    green(f"{path.name} valid JSON")

    def lookup(key):
        val = data
        for p in key.split("."):
            val = val.get(p) if isinstance(val, dict) else None
        return val

    if off_when_all_placeholders and not placeholder_ok and all(
            isinstance(lookup(k), str) and lookup(k) in PLACEHOLDER_VALUES
            for k in required_keys):
        green(f"{path.name}: not configured (setup left this feature off)")
        return data

    for key in required_keys:
        # Support nested keys like "submitter.email"
        parts = key.split(".")
        val = data
        for p in parts:
            if isinstance(val, dict):
                val = val.get(p)
            else:
                val = None
                break

        if val is None:
            red(f"{path.name}: missing key '{key}'")
        elif val == "" and key in later and not placeholder_ok:
            green(f"{path.name}: '{key}' is empty (setup asks it later)")
        elif not placeholder_ok and isinstance(val, str) and val in PLACEHOLDER_VALUES:
            red(f"{path.name}: '{key}' is still a placeholder ({val!r})")
        else:
            green(f"{path.name}: '{key}' is set")

    return data


# ---- user-profile.json ----
print("User profile:")
check_json(
    CONFIG_DIR / "user-profile.json",
    ["name", "email", "role_description", "department", "slack_channel_name"],
    placeholder_ok=CI_MODE,
    later=("role_description", "department", "slack_channel_name"),
)

# ---- scheduling-preferences.json ----
print("\nScheduling preferences:")
check_json(
    CONFIG_DIR / "scheduling-preferences.json",
    # working_hours does not belong here: hours/lunch/no-meeting prefs
    # live as tokened recurring events (wh/nm/p0/p1/p2/wr) on the
    # EA-Managed calendar, and the solver reads them live. Its absence
    # is the DESIGNED state, so the validator must not demand it.
    ["timezone", "calendars"],
    placeholder_ok=CI_MODE,
)

# ---- autonomy-tiers.json ----
print("\nAutonomy tiers:")
check_json(
    CONFIG_DIR / "autonomy-tiers.json",
    ["task_tiers"],
    placeholder_ok=CI_MODE,
)

# ---- reimbursement-config.json ----
print("\nReimbursement config:")
check_json(
    CONFIG_DIR / "reimbursement-config.json",
    ["form_url", "submitter.first_name", "submitter.email"],
    placeholder_ok=CI_MODE,
    off_when_all_placeholders=True,
)

# ---- ea-config.json (the template only) ----
# A live file may leave update out: an install the post-commit hook deploys
# has no channel (docs/updates.md), so only the template must carry one.
if CI_MODE:
    print("\nOperational config:")
    data = check_json(CONFIG_DIR / "ea-config.json", ["profile", "update.channel"],
                      placeholder_ok=True)
    channel = ((data or {}).get("update") or {}).get("channel")
    if channel in ("auto", "latest", "stable", "off"):
        green(f"ea-config.json: update.channel is {channel!r}")
    elif data is not None:
        red(f"ea-config.json: update.channel {channel!r} is not auto, latest, stable or off")
    # The routing block (preprocessor/model_routing.py): every task named,
    # each local, hosted or auto, and no value under a floor.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))
    import ea_config
    routing = (data or {}).get("routing")
    named = set(((routing or {}).get("tasks") or {}) if isinstance(routing, dict) else ())
    problems = ea_config.routing_problems(routing)
    missing = [t for t in ea_config.ROUTING_TASKS if t not in named]
    if data is not None and not problems and not missing:
        green("ea-config.json: routing names every task with a value the floors allow")
    elif data is not None:
        red(f"ea-config.json: routing: {'; '.join(problems + [f'{t} is not named' for t in missing])}")

# ---- role-vocabulary.json (preprocessor/role_vocabulary.py) ----
# The templates: the general pack's (the shipped default) and the academic
# pack's. A live install: its own file, when it has one (none is the
# designed default).
print("\nRole vocabulary:")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))
import role_vocabulary  # noqa: E402
_vocab_files = ([role_vocabulary.DEFAULT_FILE, role_vocabulary.ACADEMIC_FILE,
                 role_vocabulary.EARLIER_FILE]
                if CI_MODE else [CONFIG_DIR / "role-vocabulary.json"])
for _path in _vocab_files:
    if not CI_MODE and not _path.exists():
        green("role-vocabulary.json: none; the shipped words apply")
        continue
    _doc = role_vocabulary._read_json(_path)
    if not isinstance(_doc, dict):
        red(f"{_path.name}: {_doc or 'missing'}")
        continue
    _clean, _problems = role_vocabulary.validate(_doc)
    if _problems:
        red(f"{_path}: {'; '.join(_problems)}")
    else:
        green(f"{_path.parent.name}/{_path.name}: every key passes its check")

# ---- packs (preprocessor/packs.py) ----
# The templates: every pack directory the repository ships. A live install:
# the copy of its choice, when it has one (none: its profile decides).
print("\nPacks:")
import packs  # noqa: E402
if CI_MODE:
    for _name in packs.names():
        _problems = packs.check_dir(packs.PACKS_DIR / _name)
        if _problems:
            red(f"packs/{_name}: {'; '.join(_problems)}")
        else:
            green(f"packs/{_name}: every file passes its check")
else:
    _choice = CONFIG_DIR / packs.FILE_NAME
    if not _choice.exists():
        green(f"{packs.FILE_NAME}: none; the profile picks the pack ({packs.chosen(EA_DIR)[0]})")
    else:
        _doc = packs._read_json(_choice)
        _name = packs.resolve_name(_doc.get("pack")) if isinstance(_doc, dict) else None
        if _name:
            green(f"{packs.FILE_NAME}: the {_name} pack")
        else:
            red(f"{packs.FILE_NAME}: names no pack the repository ships")


def _chat_frontend() -> str:
    try:
        cfg = json.loads((CONFIG_DIR / "ea-config.json").read_text())
        return str((cfg.get("chat") or {}).get("frontend") or "slack")
    except (OSError, ValueError):
        return "slack"


# ---- .env (only in local mode) ----
if not CI_MODE:
    print("\nEnvironment file:")
    env_path = EA_DIR / ".env"
    if env_path.exists():
        green(f".env exists")
        # The Slack tokens live in .env.secrets beside it.
        env_text = env_path.read_text()
        secrets_path = env_path.parent / ".env.secrets"
        try:
            env_text += "\n" + secrets_path.read_text()
        except OSError:
            pass
        slack_vars = (["SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "EA_SLACK_CHANNEL_ID",
                       "EA_SLACK_CHANNEL_NAME"] if _chat_frontend() == "slack" else [])
        if not slack_vars:
            print(f"  chat frontend is {_chat_frontend()}: no Slack variables needed")
        for var in slack_vars:
            found = False
            for line in env_text.splitlines():
                if line.startswith(f"{var}="):
                    val = line.split("=", 1)[1].strip()
                    if val and "your-" not in val.lower() and "YOUR" not in val:
                        green(f"{var} is set")
                    else:
                        red(f"{var} is placeholder")
                    found = True
                    break
            if not found:
                red(f"{var} not in .env")
    else:
        red(f".env not found at {env_path}")

# ---- Summary ----
print(f"\n{'='*40}")
print(f"{PASS} passed, {FAIL} failed")
if FAIL == 0:
    print("All config checks passed!")
sys.exit(min(FAIL, 1))
