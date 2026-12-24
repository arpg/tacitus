#!/usr/bin/env bash
#
# Give the resident (ea-bot) its own Codex CLI and login, for the Codex
# harness (docs/codex-harness.md): a lane or a chat turn on Codex, and the
# ghost arm. Run as the owner,
# in a terminal, once:
#
#   bash deploy/enable-codex.sh
#
# What it does, and why each step is the owner's:
#   1. Copies the Codex binary and its resources from the owner's install
#      into ~ea-bot/.local/codex-vendor and links ~ea-bot/.local/bin/codex
#      (on a Mac a two-line script that starts it).
#      ea-bot cannot read the owner's home, and nothing in ea-bot's space
#      may come from ea-bot on trust, so the owner copies a binary it ran.
#   2. Writes ~ea-bot/.codex/config.toml: the model, no network inside the
#      sandbox, and trust for the lane directories.
#   3. Signs ea-bot in with a device code (`codex login --device-auth`):
#      the resident holds its own Codex login, as it holds its own Claude
#      login, and never the owner's token file.
#   4. Probes: `codex_cli.py probe` as ea-bot must answer OK.
# On a Mac it checks one more thing between 2 and 3: a command in Codex's
# own sandbox, run as ea-bot, writes only in its working folder and has no
# network (preprocessor/codex_confined.py). There Codex's sandbox is the
# only one around the work, so when that cannot be shown the script stops
# before the sign-in.
#
# The ghost runs as ea-bot because Codex's sandbox confines writes, not
# reads: a model shell started as the owner could read the owner's
# secrets. ea-bot cannot, by the two-user layout.
#
#   EA_CODEX_SRC   the directory holding bin/codex (default: resolved from
#                  the owner's `codex` on PATH)
#   EA_BREW_PREFIXES  where Homebrew is on a Mac (default: /opt/homebrew
#                  /usr/local); its Python runs the check and the probe
#   EA_CODEX_MODEL the model to write into ea-bot's config (default: the
#                  owner's config.toml model, else gpt-5.6-sol)
set -euo pipefail
# This script starts changing the resident's install at once, so any
# argument it does not know stops it first.
if [ "$#" -gt 0 ]; then
    case "$1" in
        --print-source) ;;
        -h|--help) awk 'NR > 1 && /^set -euo/ { exit } NR > 1 { sub(/^# ?/, ""); print }' "${BASH_SOURCE[0]}"; exit 0 ;;
        *) echo "usage: bash $0   (no arguments installs; --help prints what it does)" >&2; exit 2 ;;
    esac
fi
ON_MAC=0
[ "$(uname -s)" != Darwin ] || ON_MAC=1
if [ "$ON_MAC" = 1 ]; then
    EA_BOT_HOME="$(dscl . -read /Users/ea-bot NFSHomeDirectory 2>/dev/null | awk '/^NFSHomeDirectory:/ {print $2; exit}' || true)"
    SETUP_USER=scripts/install/setup-ea-user-macos.sh
else
    EA_BOT_HOME="$(getent passwd ea-bot 2>/dev/null | cut -d: -f6 || true)"
    SETUP_USER=scripts/install/setup-ea-user.sh
fi
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Where the real binary is. `codex` on the owner's PATH is usually npm's
# JavaScript launcher (bin/codex.js in the @openai/codex package); the
# static binary and its resources sit in the platform package beside it,
# node_modules/@openai/codex-<platform>/vendor/<triple>/. A Homebrew or
# a direct install puts the binary itself on PATH.
#   npm       node_modules/@openai/codex-<platform>/vendor/<triple>/bin/codex
#   Homebrew  <prefix>/bin/codex links to Caskroom/codex/<version>/bin/codex
#   direct    ~/.local/bin/codex links to
#             ~/.codex/packages/standalone/releases/<version>-<triple>/bin/codex

# The file behind a link. An older macOS has no `readlink -f`.
real_file() {
    if [ "$ON_MAC" = 0 ]; then readlink -f "$1"; return; fi
    local f="$1" to
    while [ -L "$f" ]; do
        to="$(readlink "$f")"
        case "$to" in /*) f="$to" ;; *) f="$(dirname "$f")/$to" ;; esac
    done
    printf '%s/%s\n' "$(cd -P "$(dirname "$f")" && pwd)" "$(basename "$f")"
}
codex_source_dir() {
    local owner real pkg vendor
    owner="$(command -v codex || true)"
    [ -n "$owner" ] || return 1
    real="$(real_file "$owner")"
    case "$real" in
        *.js)
            pkg="$(dirname "$(dirname "$real")")"
            for vendor in "$pkg"/node_modules/@openai/codex-*/vendor/*/ "$pkg"/../codex-*/vendor/*/; do
                if [ -x "$vendor/bin/codex" ]; then printf '%s\n' "${vendor%/}"; return 0; fi
            done
            return 1 ;;
        *)
            # A real binary: its directory, with resources beside it when present.
            if [ -d "$(dirname "$real")/codex-resources" ]; then printf '%s\n' "$(dirname "$real")"; return 0; fi
            if [ -d "$(dirname "$(dirname "$real")")/codex-resources" ]; then printf '%s\n' "$(dirname "$(dirname "$real")")"; return 0; fi
            printf '%s\n' "$(dirname "$real")"; return 0 ;;
    esac
}
if [ "${1:-}" = "--print-source" ]; then
    # For a check or a test: the directory the copy would come from, no sudo.
    codex_source_dir || { echo "no codex binary found behind $(command -v codex || echo 'nothing on PATH')" >&2; exit 1; }
    exit 0
fi
[ -n "$EA_BOT_HOME" ] || { echo "no ea-bot user; run $SETUP_USER first" >&2; exit 1; }
if [ -z "${EA_CODEX_SRC:-}" ]; then
    EA_CODEX_SRC="$(codex_source_dir || true)"
    [ -n "$EA_CODEX_SRC" ] || { echo "no codex binary found behind the owner's \`codex\` (npm's launcher with no platform package?); set EA_CODEX_SRC to the directory holding bin/codex" >&2; exit 1; }
fi
[ -x "$EA_CODEX_SRC/bin/codex" ] || [ -x "$EA_CODEX_SRC/codex" ] || { echo "no codex binary under $EA_CODEX_SRC" >&2; exit 1; }
BIN_DIR="$EA_CODEX_SRC/bin"; [ -d "$BIN_DIR" ] || BIN_DIR="$EA_CODEX_SRC"
echo "[codex] source: $EA_CODEX_SRC"

BOT_PATH="$EA_BOT_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
if [ "$ON_MAC" = 1 ]; then
    # Apple's /usr/bin/python3 is 3.9, too old for the check and the probe:
    # the Homebrew one ea-bot can run comes first, as in the harness
    # (codex_harness.resident_path).
    BOT_PY=""
    for v in 3.13 3.12 3.14 3.11 3.10; do
        for p in ${EA_BREW_PREFIXES:-/opt/homebrew /usr/local}; do
            if [ -z "$BOT_PY" ] && [ -x "$p/opt/python@$v/libexec/bin/python3" ]; then
                BOT_PY="$p/opt/python@$v/libexec/bin"
            fi
        done
    done
    [ -n "$BOT_PY" ] || { echo "no Homebrew Python 3.10 to 3.14 on this Mac; run: brew install python@3.12. Nothing was changed." >&2; exit 1; }
    BOT_PATH="$EA_BOT_HOME/.local/bin:$BOT_PY:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    # tar would carry the owner's file marks (quarantine among them) along,
    # and ea-bot cannot enter the folder this script was started in.
    export COPYFILE_DISABLE=1
    EA_CODEX_SRC="$(cd -P "$EA_CODEX_SRC" && pwd)"; BIN_DIR="$(cd -P "$BIN_DIR" && pwd)"
    cd /
fi
as_bot() { sudo -u ea-bot env HOME="$EA_BOT_HOME" PATH="$BOT_PATH" "$@"; }

# On a Mac: Codex's package as it was, under codex-vendor, and in
# .local/bin a small script that starts it. A Mac program sees the path it
# was started by, so through a link Codex looks for its other programs in
# .local/bin and can run no command. A new file takes the old one's place:
# macOS kills a signed program whose file was written over.
bot_file() {  # bot_file <path> <mode>, the content on stdin
    as_bot sh -c 'cat > "$1.new" && chmod "$2" "$1.new" && mv -f "$1.new" "$1"' sh "$1" "$2"
}
copy_on_mac() {
    local vendor="$EA_BOT_HOME/.local/codex-vendor" f d
    as_bot mkdir -p "$EA_BOT_HOME/.local/bin" "$vendor/bin"
    for f in codex codex-code-mode-host; do
        [ ! -f "$BIN_DIR/$f" ] || bot_file "$vendor/bin/$f" 755 < "$BIN_DIR/$f"
    done
    f=codex-package.json
    [ ! -f "$EA_CODEX_SRC/$f" ] || bot_file "$vendor/$f" 644 < "$EA_CODEX_SRC/$f"
    for d in codex-resources codex-path; do
        [ -d "$EA_CODEX_SRC/$d" ] || continue
        # Into a new folder, then in place of the old one: new files here too.
        as_bot rm -rf "$vendor/new"
        as_bot mkdir "$vendor/new"
        tar -C "$EA_CODEX_SRC" -cf - "$d" | as_bot tar -C "$vendor/new" -xf -
        as_bot rm -rf "${vendor:?}/$d"
        as_bot mv "$vendor/new/$d" "$vendor/$d"
        as_bot rmdir "$vendor/new"
    done
    printf '#!/bin/sh\nexec "%s" "$@"\n' "$vendor/bin/codex" | bot_file "$EA_BOT_HOME/.local/bin/codex" 755
    # A turn's last message goes here (codex_cli.run, last_message_dir).
    as_bot mkdir -p "$EA_BOT_HOME/.local/state/ea-lanes"
}

echo "[codex] 1/4 binary -> $EA_BOT_HOME/.local/codex-vendor"
if [ "$ON_MAC" = 1 ]; then
    copy_on_mac
else
    as_bot mkdir -p "$EA_BOT_HOME/.local/bin" "$EA_BOT_HOME/.local/codex-vendor"
    for f in "$BIN_DIR"/codex "$BIN_DIR"/codex-code-mode-host; do
        [ -f "$f" ] || continue
        as_bot sh -c "cat > '$EA_BOT_HOME/.local/codex-vendor/$(basename "$f")' && chmod 755 '$EA_BOT_HOME/.local/codex-vendor/$(basename "$f")'" < "$f"
    done
    for d in codex-resources codex-path; do
        [ -d "$EA_CODEX_SRC/$d" ] || continue
        tar -C "$EA_CODEX_SRC" -cf - "$d" | as_bot tar -C "$EA_BOT_HOME/.local/codex-vendor" -xf -
    done
    as_bot ln -sfn "$EA_BOT_HOME/.local/codex-vendor/codex" "$EA_BOT_HOME/.local/bin/codex"
fi
as_bot codex --version

MODEL="${EA_CODEX_MODEL:-$(grep -E '^model[[:space:]]*=' "$HOME/.codex/config.toml" 2>/dev/null | head -1 | sed -E 's/^[^"]*"([^"]+)".*/\1/' || true)}"
MODEL="${MODEL:-gpt-5.6-sol}"
echo "[codex] 2/4 config (model $MODEL, no network in the sandbox)"
as_bot mkdir -p "$EA_BOT_HOME/.codex"
as_bot sh -c "cat > '$EA_BOT_HOME/.codex/config.toml'" <<CFG
# Written by deploy/enable-codex.sh. The Codex harness runs codex exec
# with its own sandbox flags; this file holds the model and the policy.
model = "$MODEL"
model_reasoning_effort = "medium"

[sandbox_workspace_write]
network_access = false

[projects."$EA_BOT_HOME/.local/state/ea-lanes"]
trust_level = "trusted"
CFG
as_bot chmod 600 "$EA_BOT_HOME/.codex/config.toml"

# From the resident's own copy of the code: ea-bot cannot read the
# owner's checkout, and the lanes run from its copy anyway.
BOT_TREE="$EA_BOT_HOME/ea-system"
[ -r "$BOT_TREE/preprocessor/codex_cli.py" ] || BOT_TREE="/opt/ea-system"
if [ "$ON_MAC" = 1 ]; then
    echo "[codex] check: does Codex's own sandbox hold a command on this Mac"
    if ! as_bot sh -c "cd '$EA_BOT_HOME' && python3 '$BOT_TREE/preprocessor/codex_confined.py' check"; then
        echo "[codex] stopped before the sign-in: on this Mac it is not shown that Codex keeps a command" >&2
        echo "        inside its own folder and off the network (the line above says what failed)." >&2
        echo "        Codex cannot do the work here. Claude can. Update macOS and Codex, then run this again." >&2
        exit 1
    fi
fi

echo "[codex] 3/4 login as ea-bot (a device code; open the link in any browser)"
if as_bot codex login status 2>/dev/null | grep -q "Logged in"; then
    echo "  already logged in"
else
    as_bot codex login --device-auth
fi

echo "[codex] 4/4 probe"
as_bot sh -c "cd '$EA_BOT_HOME' && python3 '$BOT_TREE/preprocessor/codex_cli.py' probe"
echo "[codex] done. The harness: python3 preprocessor/codex_harness.py status"
