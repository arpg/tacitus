#!/usr/bin/env bash
#
# A year-long Claude login for the ea-bot user. It is also the one command
# that adds Claude to an install that works with Codex: it installs ea-bot's
# Claude Code where there is none, and after a login that works it records
# that Claude is set up, so that Settings shows the choice between the two.
#
# ea-bot's browser login (`/login`) keeps a short-lived access token that
# Claude Code renews every few hours with a refresh token. When that
# renewal is refused, the credentials are wiped and every chat turn and
# cron lane answers "Not logged in" until someone logs in again
# (docs/SETUP.md "Common failures"). `claude setup-token` makes a token
# that lasts about a year instead. Stored as env.CLAUDE_CODE_OAUTH_TOKEN
# in ea-bot's Claude settings (mode 600), it is read at every start by
# the bot, the cron lanes and scripts/ea-bot-shell.sh alike, with no
# renewal step in between. docs/macos-claude-binary.md does the same by
# hand on macOS; deploy/docker/entrypoint.sh does it in the image.
#
# Interactive, in a terminal, as the owner:
#   1. `claude setup-token` runs as ea-bot and prints a link; open it,
#      approve with the EA's Claude account, paste the code back. It then
#      prints the token.
#   2. Paste the token here (not echoed). It is written as ea-bot, so no
#      owner process writes into ea-bot's space by name.
#
# Renew about a year later: run this again and the value is replaced.
# `scripts/ea-doctor.py` reports the login; the sentinel's `ea_bot_login`
# check alerts when it lapses.
set -euo pipefail

EA_BOT_USER="${EA_BOT_USER:-ea-bot}"
CODE="$(cd "$(dirname "$0")/../.." && pwd)"
. "$CODE/deploy/models.sh"
# macOS has no getent: under pipefail its missing command would end the
# script here, so a miss falls through to dscl.
EA_BOT_HOME="$(getent passwd "$EA_BOT_USER" 2>/dev/null | cut -d: -f6)" || EA_BOT_HOME=""
if [[ -z "$EA_BOT_HOME" ]] && command -v dscl >/dev/null 2>&1; then
    EA_BOT_HOME="$(dscl . -read "/Users/$EA_BOT_USER" NFSHomeDirectory 2>/dev/null | awk '{print $2}')"
fi
[[ -n "$EA_BOT_HOME" ]] || { echo "ea-bot-token: no user $EA_BOT_USER on this host (scripts/install/setup-ea-user.sh creates it)" >&2; exit 2; }

if [[ ! -t 0 ]]; then
    echo "ea-bot-token: needs a terminal (the sign-in and the token paste both read it)" >&2
    exit 2
fi

# The Claude binary ea-bot runs, in the bot's order (ea-chat-bot.py,
# _detect_claude_bin): its own install, then the system-wide ones.
CLAUDE=""
find_claude() {
    local c
    for c in "$EA_BOT_HOME/.local/bin/claude" /usr/local/bin/claude /usr/bin/claude; do
        if (cd / && sudo -n -u "$EA_BOT_USER" test -x "$c") 2>/dev/null; then CLAUDE="$c"; return 0; fi
    done
    return 1
}
if ! find_claude; then
    (cd / && sudo -u "$EA_BOT_USER" true) || { echo "ea-bot-token: your account cannot act as $EA_BOT_USER; nothing was changed" >&2; exit 2; }
fi
if ! find_claude; then
    echo "The assistant's own account ($EA_BOT_USER) has no Claude Code yet, so this installs it there first."
    echo "It is a download from claude.ai. Your own account is not changed."
    install_claude_for_bot "$EA_BOT_HOME" && find_claude || {
        echo "ea-bot-token: Claude Code was not installed for $EA_BOT_USER. Check your internet connection, then run this again." >&2
        exit 2
    }
    echo ""
fi

SETTINGS="$EA_BOT_HOME/.claude/settings.json"

echo "1/2  claude setup-token as $EA_BOT_USER. Open the link it prints, approve with the EA's"
echo "     Claude account, paste the code back. It then prints the token."
echo ""
(cd / && sudo -u "$EA_BOT_USER" env HOME="$EA_BOT_HOME" "$CLAUDE" setup-token) || {
    echo "ea-bot-token: claude setup-token did not finish; nothing was stored" >&2
    exit 1
}
echo ""
printf '2/2  Paste the token (not echoed), then Enter: '
read -rs TOKEN
echo ""
TOKEN="${TOKEN//[[:space:]]/}"
# A setup-token begins with sk-ant- and is long; a terminal paste can
# arrive short or empty, and a stored fragment is worse than no token:
# the CLI prefers it to the browser login and every turn fails with 401.
if [[ -z "$TOKEN" ]]; then
    echo "ea-bot-token: no token pasted; nothing was stored" >&2
    exit 1
fi
if [[ "$TOKEN" != sk-ant-* || ${#TOKEN} -lt 40 ]]; then
    echo "ea-bot-token: the paste gave ${#TOKEN} characters; a token begins with sk-ant- and is longer than 40. Nothing was stored. Copy the whole token and run this again." >&2
    exit 1
fi

# The write runs as ea-bot: the settings file is ea-bot's, and an owner
# write into ea-bot's space by name would follow a planted link.
printf '%s' "$TOKEN" | (cd / && sudo -u "$EA_BOT_USER" env HOME="$EA_BOT_HOME" python3 -c '
import json, os, sys
path = sys.argv[1]
token = sys.stdin.read().strip()
try:
    d = json.loads(open(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb").read().decode("utf-8"))
except FileNotFoundError:
    d = {}
except (OSError, ValueError, RecursionError):
    d = None
if not isinstance(d, dict) or not isinstance(d.get("env", {}), dict):
    sys.exit("ea-bot-token: " + path + " cannot be read or is damaged, so it was left as it is and the token was not stored. "
             "Correct the file or move it away, then run this again.")
d.setdefault("env", {})["CLAUDE_CODE_OAUTH_TOKEN"] = token
os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
with os.fdopen(fd, "w") as f:
    f.write(json.dumps(d, indent=2) + "\n")
os.replace(path + ".tmp", path)
os.chmod(path, 0o600)
print("stored: env.CLAUDE_CODE_OAUTH_TOKEN in " + path + " (mode 600)")
' "$SETTINGS")
unset TOKEN

# `claude auth status` reports a stored token as a login whatever the
# server says of it, so the proof is one real turn on it. A refused token
# is removed again, and the browser login, when there is one, stays in use.
echo ""
echo "Verifying with one short call as $EA_BOT_USER..."
VERDICT="$(cd / && sudo -u "$EA_BOT_USER" env HOME="$EA_BOT_HOME" "$CLAUDE" -p "Reply with the word OK" --model haiku --output-format json 2>/dev/null < /dev/null \
    | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    print("no answer"); sys.exit(0)
print("ok" if not d.get("is_error") else "error: " + str(d.get("result", ""))[:160])
')"
if [[ "$VERDICT" != ok ]]; then
    (cd / && sudo -u "$EA_BOT_USER" env HOME="$EA_BOT_HOME" python3 -c '
import json, os, sys
path = sys.argv[1]
d = json.load(open(path))
env = d.get("env") or {}
env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
if env:
    d["env"] = env
else:
    d.pop("env", None)
fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
with os.fdopen(fd, "w") as f:
    f.write(json.dumps(d, indent=2) + "\n")
os.replace(path + ".tmp", path)
os.chmod(path, 0o600)
' "$SETTINGS")
    echo "ea-bot-token: the token did not work ($VERDICT); removed again, the browser login stays in use. Make a new one and run this again." >&2
    exit 1
fi
echo "ok: one turn ran on the stored token."
(cd / && sudo -u "$EA_BOT_USER" env HOME="$EA_BOT_HOME" "$CLAUDE" auth status 2>/dev/null) | grep -E '"(loggedIn|authMethod)"' || true

# Under sudo the records are still yours: they are written as you.
OWNER="$(id -un)" OWNER_HOME="$HOME"
if [[ "$(id -u)" = 0 && -n "${SUDO_USER:-}" ]]; then
    OWNER="$SUDO_USER"
    OWNER_HOME="$(getent passwd "$OWNER" 2>/dev/null | cut -d: -f6)" || OWNER_HOME=""
    if [[ -z "$OWNER_HOME" ]] && command -v dscl >/dev/null 2>&1; then
        OWNER_HOME="$(dscl . -read "/Users/$OWNER" NFSHomeDirectory 2>/dev/null | awk '{print $2}')" || OWNER_HOME=""
    fi
fi
as_you() {
    if [[ "$(id -un)" = "$OWNER" ]]; then "$@"
    else (cd / && sudo -n -u "$OWNER" env HOME="$OWNER_HOME" EA_BOT_HOME="$EA_BOT_HOME" "$@"); fi
}
PY="$OWNER_HOME/.local/share/ea-system/bin/python3"
[[ -x "$PY" ]] || PY=python3
routing() { as_you "$PY" "$CODE/preprocessor/model_routing.py" "$@"; }
# The token answered, so the record of a refused sign-in is over.
[[ -z "$OWNER_HOME" ]] || as_you "$PY" "$CODE/preprocessor/claude_login.py" answered >/dev/null 2>&1 || true
# Claude beside Codex. With both picked and Claude to do the work, Claude
# takes the work now that it can. In every other case the AI that does the
# work now goes on doing it, until you pick the other one. A record that
# fails never undoes the login.
recorded=1
if [[ -n "$OWNER_HOME" && "$OWNER" != root ]]; then
    if [[ "$(models_picked "$OWNER_HOME")" = codex ]] || ! routing needs claude >/dev/null 2>&1; then
        worker=codex
        if [[ "$(models_picked "$OWNER_HOME")" = "claude codex" ]] && [[ "$(models_worker "$OWNER_HOME")" = claude ]]; then
            worker=claude
        fi
        [[ "$worker" = claude ]] || routing set-hosted codex --if-not-chosen >/dev/null 2>&1 || true
        routing set-up --add claude >/dev/null || recorded=0
        [[ "$worker" = codex ]] || routing set-hosted claude --if-not-chosen >/dev/null 2>&1 || true
        as_you bash "$CODE/deploy/models.sh" add claude || recorded=0
    fi
fi
if [[ "$recorded" = 0 ]]; then
    echo "The login works, but the list of models was not updated. To do it, run:" >&2
    echo "  $PY $CODE/preprocessor/model_routing.py set-up --add claude" >&2
elif models_want_codex "$OWNER_HOME" && routing needs codex >/dev/null 2>&1; then
    NOW="$(models_now routing)"
    echo "Claude and Codex are both set up.${NOW:+ $NOW does the work.} The web app's Settings page now has the choice \"Claude or Codex\"."
fi
echo "Claude Code reads it at every start. Renew in about a year: run this script again. The doctor (scripts/ea-doctor.py) reports the login."
