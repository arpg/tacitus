#!/bin/bash
# ea-service-run.sh: the macOS stand-in for systemd's EnvironmentFile=.
#
# launchd runs the EA's owner-side services (the chat bot, the mail mediator)
# through this launcher, installed root-owned at
# /usr/local/libexec/ea-service-run.sh by deploy/macos/install-services.sh.
# It loads the owner-private environment files, then execs the service.
#
#   ea-service-run.sh [--env FILE]... [--sandbox PROFILE] -- PROGRAM [ARG]...
#
# Each --env file is read as KEY=VALUE lines, the subset systemd accepts:
# blank lines and '#'/';' comments skipped, one pair of matching outer quotes
# stripped. Nothing is evaluated as shell. A missing file is skipped, as
# `EnvironmentFile=-` does. A present file must be a regular file owned by
# this process's user and writable by no one else, in a directory that is
# the same; otherwise the service does not start. ea-bot can write neither,
# nor can the mail mediator in its sandbox. Only the keys in ALLOWED_KEYS
# are exported; any other is named on stderr and left out.
#
# --sandbox runs the program under /usr/bin/sandbox-exec with PROFILE, the
# macOS stand-in for the systemd sandbox lines (deploy/macos/mediator-sandbox.sh
# writes the mail mediator's). The profile must be a regular file root owns
# and no one else may write, in a directory that is the same; a missing or
# loose profile stops the service rather than run it unconfined.
set -euo pipefail

die() { echo "ea-service-run: $*" >&2; exit 78; }   # 78: EX_CONFIG

owner_only() {   # $1: path; true when owned by us and not group/world-writable
    [ -O "$1" ] && [ ! -L "$1" ] && [ $(( 0$(stat -f %Lp "$1") & 022 )) -eq 0 ]
}

# The only keys an env file may export: bot.env's two and owner_trust.py's
# SECRET_KEYS, DOTENV_SETTING_KEYS and PRIVATE_SETTING_KEYS
# (tests/test_mediator_sandbox_macos.py keeps them the same). Nothing else,
# so no file can hand a service a loader, shell, Python or proxy variable
# (DYLD_*, BASH_ENV, PYTHONPATH, HTTPS_PROXY and their kind).
ALLOWED_KEYS="CLAUDE_BIN EA_MODEL SLACK_BOT_TOKEN SLACK_APP_TOKEN GRAPH_CLIENT_SECRET EA_DASH_TOKEN
TWOCAPTCHA_API_KEY REMOTE_LLM_API_KEY NTFY_TOKEN EA_SLACK_CHANNEL_ID GRAPH_AUTH_METHOD GRAPH_CLIENT_ID
GRAPH_SCOPES GRAPH_AUTHORITY GRAPH_REDIRECT_URI"
ALLOWED_KEYS="$(echo $ALLOWED_KEYS)"

root_only() {    # $1: path; true when owned by root and not group/world-writable
    [ ! -L "$1" ] && [ "$(stat -f %u "$1")" = 0 ] && [ $(( 0$(stat -f %Lp "$1") & 022 )) -eq 0 ]
}

load_env() {
    local f="$1" line key val
    [ -e "$f" ] || [ -L "$f" ] || return 0
    [ -f "$f" ] || die "$f is not a regular file"
    owner_only "$f" || die "$f must be owned by $(id -un) and writable by no one else"
    owner_only "$(dirname "$f")" || die "$(dirname "$f") must be owned by $(id -un) and writable by no one else"
    while IFS= read -r line || [ -n "$line" ]; do
        line="${line#"${line%%[![:space:]]*}"}"
        case "$line" in ''|'#'*|';'*) continue ;; esac
        key="${line%%=*}"
        [ "$key" != "$line" ] || continue
        key="${key%"${key##*[![:space:]]}"}"
        [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
        case " $ALLOWED_KEYS " in
            *" $key "*) ;;
            *) echo "ea-service-run: $f: $key is not a key a service takes; not exported" >&2; continue ;;
        esac
        val="${line#*=}"
        val="${val#"${val%%[![:space:]]*}"}"
        val="${val%"${val##*[![:space:]]}"}"
        if [ "${#val}" -ge 2 ]; then
            case "$val" in
                \"*\") val="${val:1:${#val}-2}" ;;
                \'*\') val="${val:1:${#val}-2}" ;;
            esac
        fi
        export "$key=$val"
    done < "$f"
}

SANDBOX=""
while [ $# -gt 0 ]; do
    case "$1" in
        --env) [ $# -ge 2 ] || die "--env needs a file"; load_env "$2"; shift 2 ;;
        --sandbox) [ $# -ge 2 ] || die "--sandbox needs a profile"; SANDBOX="$2"; shift 2 ;;
        --) shift; break ;;
        *) die "unexpected argument: $1" ;;
    esac
done
[ $# -gt 0 ] || die "no program given"
if [ -n "$SANDBOX" ]; then
    [ -f "$SANDBOX" ] || die "the sandbox profile $SANDBOX is missing; re-run deploy/macos/install-services.sh"
    root_only "$SANDBOX" && root_only "$(dirname "$SANDBOX")" \
        || die "the sandbox profile $SANDBOX and its folder must be root's and writable by no one else"
    exec /usr/bin/sandbox-exec -f "$SANDBOX" "$@"
fi
exec "$@"
