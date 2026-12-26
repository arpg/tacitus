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
#   1. Copies the Codex package (the program in bin/, with the programs it
#      brings beside that folder) from the owner's install into
#      ~ea-bot/.local/codex-vendor and links ~ea-bot/.local/bin/codex (on a
#      Mac a two-line script that starts it). It also makes the folder a
#      turn's last message goes to.
#      ea-bot cannot read the owner's home, and nothing in ea-bot's space
#      may come from ea-bot on trust, so the owner copies a binary it ran.
#   2. Writes ~ea-bot/.codex/config.toml: the model, no network inside the
#      sandbox, and trust for the lane directories.
#   3. Signs ea-bot in with a device code (`codex login --device-auth`):
#      the resident holds a Codex login of its own, never the owner's token
#      file.
#   4. Probes: `codex_cli.py probe` as ea-bot must answer OK. Then it writes
#      down that Codex is set up, and gives the work to Codex when you picked
#      Codex for it in install.sh and no choice is made yet.
# On a Mac it checks one more thing between 2 and 3: a command in Codex's
# own sandbox, run as ea-bot, writes only in its working folder and has no
# network (preprocessor/codex_confined.py). There Codex's sandbox is the
# only one around the work, so the new copy and its settings wait in
# folders of their own until that is shown. When it is not, the script
# removes them and stops before the sign-in. It then checks the Codex that
# ea-bot had before, and removes that one only when the check answered that
# a command got out. The owner's own Codex sorts mail only while a record in
# the owner's private folder names it, by path and hash, as the one that
# passed. The script removes the record before the check and writes it after
# a pass. After an update of Codex the updater does the same check, or this
# script run again.
# Stopped before the new copy is in place (Ctrl-C, or a step that fails), the
# script leaves ea-bot's Codex and settings as they were, on Linux too.
# Run again, it keeps the model and the effort that ea-bot's settings name.
#
# The updater (scripts/update.py, docs/updates.md) keeps the copy current with
# two short forms. They ask nothing, use no root right, make no model call and
# never touch ea-bot's settings or sign-in:
#   --refresh [version]  when the owner's Codex is newer than ea-bot's: copy it
#                  beside the one in use, prove it as ea-bot (it starts, it
#                  reads the sign-in, it knows the options of a turn, and a
#                  command stays in its sandbox), then put it in place in one
#                  step and keep the old one in codex-vendor.old. `version` is
#                  one that was tried here and is not to be tried again.
#   --go-back      put codex-vendor.old back.
# The last line of each says what was done: "refresh: none", "current V",
# "updated OLD NEW", "held V", "refused V why" or "back V".
#
# The ghost runs as ea-bot because Codex's sandbox confines writes, not
# reads: a model shell started as the owner could read the owner's
# secrets. ea-bot cannot, by the two-user layout.
#
#   EA_CODEX_SRC   the directory holding bin/codex (default: resolved from
#                  the owner's `codex` on PATH)
#   EA_CODEX_BIN   the owner's `codex` to take, when it is not the first on PATH
#   EA_CODEX_MODEL the model to write into ea-bot's config (default: the one
#                  that is there, else the owner's config.toml model, else
#                  gpt-5.6-sol)
set -euo pipefail
# This script starts changing the resident's install at once, so any
# argument it does not know stops it first.
MODE=setup
if [ "$#" -gt 0 ]; then
    case "$1" in
        --print-source) ;;
        --refresh|--go-back) MODE="${1#--}" ;;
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
BREW_PREFIXES="/opt/homebrew /usr/local"
. "$SCRIPT_DIR/deploy/models.sh"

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
    owner="$(command -v "${1:-codex}" || true)"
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
if [ "$MODE" = go-back ]; then
    EA_CODEX_SRC=/     # nothing is copied
elif [ -z "${EA_CODEX_SRC:-}" ]; then
    EA_CODEX_SRC="$(codex_source_dir "${EA_CODEX_BIN:-codex}" || true)"
    [ -n "$EA_CODEX_SRC" ] || { echo "no codex binary found behind the owner's \`codex\` (npm's launcher with no platform package?); set EA_CODEX_SRC to the directory holding bin/codex" >&2; exit 1; }
fi
[ "$MODE" = go-back ] || [ -x "$EA_CODEX_SRC/bin/codex" ] || [ -x "$EA_CODEX_SRC/codex" ] || { echo "no codex binary under $EA_CODEX_SRC" >&2; exit 1; }
BIN_DIR="$EA_CODEX_SRC/bin"; [ -d "$BIN_DIR" ] || BIN_DIR="$EA_CODEX_SRC"
[ "$MODE" = go-back ] || echo "[codex] source: $EA_CODEX_SRC"

BOT_PATH="$EA_BOT_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
# The Python in the commands this script prints.
PY=python3
if [ "$ON_MAC" = 1 ]; then
    # Apple's /usr/bin/python3 is 3.9, too old for the check and the probe:
    # the Homebrew one ea-bot can run comes first, looked for in the same
    # two places as a turn's (codex_harness.system_path) when the chat
    # service's PATH leads with no Python of its own.
    BOT_PY=""
    for v in 3.13 3.12 3.14 3.11 3.10; do
        for p in $BREW_PREFIXES; do
            if [ -z "$BOT_PY" ] && [ -x "$p/opt/python@$v/libexec/bin/python3" ]; then
                BOT_PY="$p/opt/python@$v/libexec/bin"
            fi
        done
    done
    [ -n "$BOT_PY" ] || { echo "no Homebrew Python 3.10 to 3.14 on this Mac; run: brew install python@3.12. Nothing was changed." >&2; exit 1; }
    PY="$BOT_PY/python3"
    BOT_PATH="$EA_BOT_HOME/.local/bin:$BOT_PY:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    # tar would carry the owner's file marks (quarantine among them) along,
    # and ea-bot cannot enter the folder this script was started in.
    export COPYFILE_DISABLE=1
    EA_CODEX_SRC="$(cd -P "$EA_CODEX_SRC" && pwd)"; BIN_DIR="$(cd -P "$BIN_DIR" && pwd)"
    cd /
fi
# With nobody at the terminal sudo asks for no password: it fails.
ASK=()
[ "$MODE" = setup ] || ASK=(-n)
as_bot() { sudo -u ea-bot ${ASK[@]+"${ASK[@]}"} env HOME="$EA_BOT_HOME" PATH="$BOT_PATH" "$@"; }
[ "$MODE" = setup ] || as_bot true 2>/dev/null \
    || { echo "your account cannot act as ea-bot without a password" >&2; exit 1; }

routing() { "$PY" "$SCRIPT_DIR/preprocessor/model_routing.py" "$@"; }
# claude_here: Claude is set up, so it takes the work Codex does not do. Only
# the program's own "not set up" (exit 3) says that it is not.
claude_here() { local rc=0; routing needs claude >/dev/null 2>&1 || rc=$?; [ "$rc" != 3 ]; }
# Who sorts the mail while the owner's own Codex does not.
meanwhile() { if claude_here; then echo "Claude does that."; else echo "No mail is sorted until then."; fi; }

# Codex's package as it was, in a folder beside the one in use (VENDOR_NEW):
# Codex finds the programs it brings (codex-path/rg among them) only when it
# is in bin/ with their folders beside bin/. It takes the place of the one in
# use whole (use_new_copy), when it has started. On a Mac that is only after
# the check, so a Codex that does not hold a command never replaces one that
# does, and the new settings wait in SETTINGS_NEW, which the check gives
# Codex as its settings folder.
SETTINGS="$EA_BOT_HOME/.codex"
SETTINGS_NEW="$EA_BOT_HOME/.local/codex-settings.new"
VENDOR="$EA_BOT_HOME/.local/codex-vendor"
VENDOR_NEW="$VENDOR.new"
LAUNCHER="$EA_BOT_HOME/.local/bin/codex"
# The owner's Codex that passed the check, by path and hash: the only one
# that sorts mail on a Mac (hosted_text.owner_checked).
CHECKED="${EA_PRIVATE_DIR:-$HOME/.ea-private}/codex-checked"
copy_package() {
    local f d
    as_bot rm -rf "$VENDOR_NEW"
    as_bot mkdir -p "$EA_BOT_HOME/.local/bin" "$VENDOR_NEW/bin"
    for f in codex codex-code-mode-host; do
        [ -f "$BIN_DIR/$f" ] || continue
        as_bot sh -c 'cat > "$1" && chmod 755 "$1"' sh "$VENDOR_NEW/bin/$f" < "$BIN_DIR/$f"
    done
    f=codex-package.json
    [ ! -f "$EA_CODEX_SRC/$f" ] || as_bot sh -c 'cat > "$1"' sh "$VENDOR_NEW/$f" < "$EA_CODEX_SRC/$f"
    for d in codex-resources codex-path; do
        [ -d "$EA_CODEX_SRC/$d" ] || continue
        tar -C "$EA_CODEX_SRC" -cf - "$d" | as_bot tar -C "$VENDOR_NEW" -xf -
    done
    # A turn's last message goes here (codex_cli.run, last_message_dir).
    as_bot mkdir -p "$EA_BOT_HOME/.local/state/ea-lanes"
}
# .local/bin/codex starts the Codex in VENDOR: a link on Linux, a small script
# on a Mac. A Mac program sees the path it was started by, so through a link
# Codex looks for its other programs in .local/bin and can run no command. An
# older copy can be flat, with no bin/.
point_launcher() {
    local program="$VENDOR/bin/codex"
    as_bot test -x "$program" || program="$VENDOR/codex"
    if [ "$ON_MAC" = 0 ]; then
        as_bot sh -c 'rm -f "$2.new" && ln -s "$1" "$2.new" && mv -f "$2.new" "$2"' sh "$program" "$LAUNCHER"
        return
    fi
    printf '#!/bin/sh\nexec "%s" "$@"\n' "$program" \
        | as_bot sh -c 'cat > "$1.new" && chmod 755 "$1.new" && mv -f "$1.new" "$1"' sh "$LAUNCHER"
}
# The new copy in place of the old one. The files are new ones, never the old
# ones written over: macOS kills a signed program whose file was written
# over, and Linux refuses to write one that runs.
use_new_copy() {
    ! as_bot test -e "$VENDOR" || as_bot mv "$VENDOR" "$VENDOR.old"
    as_bot mv "$VENDOR_NEW" "$VENDOR"
    point_launcher
    if [ "$ON_MAC" = 0 ]; then
        as_bot rm -rf "$VENDOR.old"
        return
    fi
    as_bot mkdir -p "$SETTINGS"
    as_bot mv -f "$SETTINGS_NEW/config.toml" "$SETTINGS/config.toml"
    as_bot rm -rf "$VENDOR.old" "$SETTINGS_NEW"
}
# What a run that was killed between the moves of use_new_copy left: the
# checked Codex goes back when nothing is in its place, else it is stale.
settle_old_copy() {
    if as_bot test -e "$VENDOR"; then
        as_bot rm -rf "$VENDOR.old"
    elif as_bot test -e "$VENDOR.old"; then
        as_bot mv "$VENDOR.old" "$VENDOR"
    fi
}
drop_new_copy() { as_bot rm -rf "$VENDOR_NEW" "$SETTINGS_NEW"; }
# The script ends before the new copy is in place, for a reason it has not
# said: what waited goes, and what ea-bot had stays.
PLACING=0
left_early() {
    local rc=$?
    trap '' INT TERM HUP
    trap - EXIT
    if [ "$PLACING" = 1 ]; then
        settle_old_copy && drop_new_copy || true
        echo "[codex] stopped while the new Codex was put in place. Run this again." >&2
    elif settle_old_copy && drop_new_copy; then
        echo "[codex] stopped. The new Codex is not installed. A Codex that ea-bot had before, and its settings, stay as they were." >&2
        [ "$ON_MAC" = 0 ] || [ -e "$CHECKED" ] || echo "        Your own Codex sorts no mail until a run of this step passes. $(meanwhile)" >&2
    else
        echo "[codex] stopped, and ea-bot's account could not be cleaned up. Run this again." >&2
    fi
    exit "$rc"
}
# holds <program> <settings folder>: a command in that Codex's own sandbox
# stays in its folder and off the network, shown as ea-bot; prints the
# reason either way. HELD is the check's answer: 0 it holds, 3 a command got
# out, anything else no clear answer. An interrupt is no answer: sudo can
# take Ctrl-C from the terminal for itself, so it shows here as an exit code.
holds() {
    HELD=0
    as_bot sh -c 'cd "$1" && CODEX_HOME="$3" EA_CODEX_BIN="$2" exec python3 "$4" check' \
        sh "$EA_BOT_HOME" "$1" "$2" "$BOT_TREE/preprocessor/codex_confined.py" || HELD=$?
    case "$HELD" in 129|130|143) exit "$HELD" ;; esac
    [ "$HELD" = 0 ]
}
# No check has passed until this one does.
forget_checked() {
    if ! rm -f "$CHECKED" 2>/dev/null; then
        echo "[codex] $CHECKED cannot be removed, so the check was not run." >&2
        echo "        Your own Codex may still sort your mail. Repair that folder, then run this again." >&2
        give_work_to_claude
        exit 1
    fi
}
# The Codex a scheduled job starts: cron's PATH finds Homebrew's first, then
# hosted_text.owner_binary's own two places. Empty when there is none.
scheduled_codex() {
    local f last=""
    for f in $BREW_PREFIXES; do
        [ ! -x "$f/bin/codex" ] || { printf '%s\n' "$f/bin/codex"; return; }
    done
    for f in "$HOME/.local/bin" "$HOME"/.nvm/versions/node/*/bin; do
        [ -x "$f/codex" ] || continue
        case "$f" in "$HOME"/.nvm/*) last="$f/codex" ;; *) printf '%s\n' "$f/codex"; return ;; esac
    done
    [ -z "$last" ] || printf '%s\n' "$last"
}
file_hash() { if command -v shasum >/dev/null; then shasum -a 256; else sha256sum; fi | cut -d' ' -f1; }
# The record of a pass, when the owner's command starts the very program that
# was checked (EA_CODEX_SRC can name another one): one line, hash and path,
# for the file the command is, and one for the program when npm's launcher
# starts it. An update changes one of them, and then the record is no longer true.
record_checked() {
    local cmd src real hash lines other
    cmd="$(command -v "${EA_CODEX_BIN:-codex}" || true)"
    src="$(codex_source_dir "${EA_CODEX_BIN:-codex}" || true)"
    [ ! -d "$src/bin" ] || src="$src/bin"
    if [ -z "$cmd" ] || ! [ "$src/codex" -ef "$BIN_DIR/codex" ]; then
        echo "[codex] The Codex that passed is not the one your own account starts (${cmd:-none found})." >&2
        echo "        Your own Codex sorts no mail until this is changed. $(meanwhile) To change it, run this without EA_CODEX_SRC." >&2
        return
    fi
    real="$(real_file "$cmd")"
    hash="$(file_hash < "$src/codex")"
    if [ -z "$hash" ] || [ "$hash" != "$(as_bot cat "$VENDOR/bin/codex" | file_hash)" ]; then
        echo "[codex] Your own Codex changed while this ran, so it sorts no mail until you run this again. $(meanwhile)" >&2
        return
    fi
    lines="$(file_hash < "$real")  $real"
    [ "$real" -ef "$src/codex" ] || lines="$lines
$hash  $src/codex"
    if ! { mkdir -p -m 700 "$(dirname "$CHECKED")" && (umask 077; printf '%s\n' "$lines" > "$CHECKED"); } 2>/dev/null; then
        echo "[codex] $CHECKED cannot be written, so your own Codex sorts no mail until it can. $(meanwhile)" >&2
        echo "        Repair that folder, then run this again." >&2
        return
    fi
    other="$(scheduled_codex)"
    if [ -n "$other" ] && ! [ "$other" -ef "$cmd" ]; then
        echo "[codex] This Mac has a second Codex, and scheduled work starts that one: $other" >&2
        echo "        It sorts no mail until it passes this step. $(meanwhile) To check it, run:" >&2
        echo "        EA_CODEX_BIN=$(printf '%q' "$other") bash $(printf '%q' "$SCRIPT_DIR/deploy/enable-codex.sh")" >&2
    fi
}
# The commands that put Claude back, in full: Apple's own python3 is too old
# for them. With no Claude here, the one command that adds it.
give_work_to_claude() {
    local back
    if ! claude_here; then
        echo "        Claude is not set up on this computer. To add it, run: bash $(printf '%q' "$SCRIPT_DIR/scripts/install/ea-bot-token.sh")" >&2
        return
    fi
    back="$(printf '%q %q set-hosted' "$PY" "$SCRIPT_DIR/preprocessor/model_routing.py")"
    echo "        To give the work to Claude, run: $back claude" >&2
    echo "        A task you set to Codex on its own stays on Codex after that. Change it on the Settings page," >&2
    echo "        or run: $back --clear-task <task>" >&2
}

# The resident's own copy of the code: ea-bot cannot read the owner's
# checkout, and the lanes run from its copy anyway.
BOT_TREE="$EA_BOT_HOME/ea-system"
if [ "$ON_MAC" = 1 ]; then
    as_bot test -r "$BOT_TREE/preprocessor/codex_cli.py" || BOT_TREE="/opt/ea-system"
    if ! as_bot test -r "$BOT_TREE/preprocessor/codex_confined.py"; then
        echo "[codex] ea-bot's copy of the code is older than this step: it has no check of Codex's sandbox." >&2
        echo "        Run: bash scripts/deploy.sh --to $EA_BOT_HOME/ea-system   Then run this again. Nothing was changed." >&2
        exit 1
    fi
else
    [ -r "$BOT_TREE/preprocessor/codex_cli.py" ] || BOT_TREE="/opt/ea-system"
fi

# ── the updater's two forms ──────────────────────────────────────────
# The version a Codex says, as one word; empty when it does not start.
version_of() { "$@" --version 2>/dev/null | awk 'NR == 1 { print $NF }' | tr -cd 'A-Za-z0-9.+-' | cut -c1-40 || true; }
# newer <a> <b>: a is a later release than b. Any release is later than none.
newer() {
    awk -v a="$1" -v b="$2" 'BEGIN {
        split(a, x, /[.+-]/); split(b, y, /[.+-]/)
        for (i = 1; i <= 3; i++) if (x[i] + 0 != y[i] + 0) exit !(x[i] + 0 > y[i] + 0)
        exit b != "" }'
}
says_signed_in() {
    local said
    said="$(as_bot env CODEX_HOME="$SETTINGS" "$1" login status 2>&1)" && grep -q "^Logged in" <<< "$said"
}
knows_the_options() {
    as_bot sh -c 'cd "$1" && EA_CODEX_BIN="$2" exec python3 "$3" accepts' \
        sh "$EA_BOT_HOME" "$1" "$BOT_TREE/preprocessor/codex_cli.py" >/dev/null 2>&1
}
# proves <new program>: it does the work that the one in use does, shown as
# ea-bot; WHY says what is missing. Where the one in use fails a test too, the
# test says nothing about the new one. The sandbox is no such test: a command
# that got out always refuses, and on a Mac, where nothing else is around a
# turn's work, so does an answer that is not clear.
proves() {
    WHY=""
    if ! says_signed_in "$1" && says_signed_in "$LAUNCHER"; then
        WHY="it does not read the sign-in"
    elif ! knows_the_options "$1" && knows_the_options "$LAUNCHER"; then
        WHY="it does not know the options of a turn"
    elif ! holds "$1" "$SETTINGS" >/dev/null 2>&1; then
        if [ "$HELD" = 3 ]; then
            WHY="a command got out of its sandbox"
        elif [ "$ON_MAC" = 1 ] || holds "$LAUNCHER" "$SETTINGS" >/dev/null 2>&1; then
            WHY="it is not shown that its sandbox holds a command"
        fi
    fi
    [ -z "$WHY" ]
}
# swap <from> <aside>: <from> into VENDOR and what is there into <aside>, in
# one command, so a stop leaves one of the two in place.
swap() {
    trap '' INT TERM HUP
    as_bot sh -c 'rm -rf "$3" && { [ ! -e "$1" ] || mv "$1" "$3"; } \
        && { mv "$2" "$1" || { [ ! -e "$3" ] || mv "$3" "$1"; exit 1; }; }' sh "$VENDOR" "$1" "$2"
    point_launcher
    trap - INT TERM HUP
}
has_old() { [ -n "$(version_of as_bot "$VENDOR.old/bin/codex")$(version_of as_bot "$VENDOR.old/codex")" ]; }
# The copy from before the last refresh, where it still starts.
go_back() {
    has_old || return 1
    swap "$VENDOR.old" "$VENDOR_NEW"
    as_bot rm -rf "$VENDOR_NEW"
}
refresh() {
    local refused="$1" now new
    # What a run that was stopped inside `swap` left.
    if ! as_bot test -e "$VENDOR" && as_bot test -e "$VENDOR.old"; then
        as_bot mv "$VENDOR.old" "$VENDOR"
        point_launcher
    fi
    as_bot test -e "$VENDOR" || { echo "refresh: none"; return; }
    now="$(version_of as_bot "$LAUNCHER")"
    if [ -z "$now" ] && go_back; then
        echo "refresh: back $(version_of as_bot "$LAUNCHER")"
        return
    fi
    new="$(version_of "$BIN_DIR/codex")"
    [ -n "$new" ] || { echo "your own Codex does not start: $BIN_DIR/codex" >&2; exit 1; }
    newer "$new" "$now" || { echo "refresh: current $now"; return; }
    [ "$new" != "$refused" ] || { echo "refresh: held $new"; return; }
    trap 'as_bot rm -rf "$VENDOR_NEW"' EXIT
    trap 'exit 143' INT TERM HUP
    copy_package
    if [ "$(version_of as_bot "$VENDOR_NEW/bin/codex")" != "$new" ]; then
        echo "refresh: refused $new it does not start as ea-bot"
    elif ! proves "$VENDOR_NEW/bin/codex"; then
        echo "refresh: refused $new $WHY"
    else
        swap "$VENDOR_NEW" "$VENDOR.old"
        if [ "$(version_of as_bot "$LAUNCHER")" = "$new" ]; then
            [ "$ON_MAC" = 0 ] || record_checked
            echo "refresh: updated ${now:--} $new"
        else
            go_back || true
            echo "refresh: refused $new it does not start in its place"
        fi
    fi
}
if [ "$MODE" != setup ]; then
    if [ "$MODE" = refresh ]; then
        refresh "${2:-}"
    elif go_back; then
        echo "refresh: back $(version_of as_bot "$LAUNCHER")"
    else
        echo "refresh: none"
    fi
    exit 0
fi

# From here a stop would leave half of each copy.
place_new_copy() {
    trap '' INT TERM HUP
    PLACING=1
    use_new_copy
    trap - EXIT INT TERM HUP
}

echo "[codex] 1/4 binary -> $VENDOR"
settle_old_copy
trap left_early EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
copy_package
as_bot "$VENDOR_NEW/bin/codex" --version
[ "$ON_MAC" = 1 ] || place_new_copy

# setting <name>: its value in the config.toml on standard input.
setting() { grep -E "^$1[[:space:]]*=" | head -1 | sed -nE 's|^[^"]*"([A-Za-z0-9._:/-]+)".*|\1|p' || true; }
HAS="$(as_bot cat "$SETTINGS/config.toml" 2>/dev/null || true)"
MODEL="${EA_CODEX_MODEL:-$(printf '%s\n' "$HAS" | setting model)}"
# A first `codex login` leaves no config.toml: that is no failure.
MODEL="${MODEL:-$({ cat "$HOME/.codex/config.toml" 2>/dev/null || true; } | setting model)}"
MODEL="${MODEL:-gpt-5.6-sol}"
EFFORT="$(printf '%s\n' "$HAS" | setting model_reasoning_effort)"
EFFORT="${EFFORT:-medium}"
echo "[codex] 2/4 config (model $MODEL, no network in the sandbox)"
CONF_DIR="$EA_BOT_HOME/.codex"
[ "$ON_MAC" = 0 ] || { CONF_DIR="$SETTINGS_NEW"; as_bot rm -rf "$CONF_DIR"; }
as_bot mkdir -p "$CONF_DIR"
as_bot sh -c "cat > '$CONF_DIR/config.toml'" <<CFG
# Written by deploy/enable-codex.sh. The Codex harness runs codex exec
# with its own sandbox flags; this file holds the model and the policy.
model = "$MODEL"
model_reasoning_effort = "$EFFORT"

[sandbox_workspace_write]
network_access = false

[projects."$EA_BOT_HOME/.local/state/ea-lanes"]
trust_level = "trusted"
CFG
as_bot chmod 600 "$CONF_DIR/config.toml"

if [ "$ON_MAC" = 1 ]; then
    echo "[codex] check: does Codex's own sandbox hold a command on this Mac"
    forget_checked
    if holds "$VENDOR_NEW/bin/codex" "$SETTINGS_NEW"; then
        place_new_copy
        record_checked
    else
        drop_new_copy
        echo "[codex] stopped before the sign-in: on this Mac it is not shown that this Codex keeps a command" >&2
        echo "        inside its own folder and off the network (the line above says what failed). It is not installed." >&2
        echo "        Your Codex also sorts no mail until a run of this step passes. $(meanwhile)" >&2
        if as_bot test -e "$LAUNCHER"; then
            echo "[codex] check: the Codex ea-bot has already"
            if holds "$LAUNCHER" "$SETTINGS"; then
                trap - EXIT
                echo "        The Codex ea-bot had before passes the same check. It stays, with its settings." >&2
                exit 1
            fi
            if [ "$HELD" != 3 ]; then
                trap - EXIT
                echo "        The check gave no clear answer about the Codex ea-bot had before, so it stays, and work" >&2
                echo "        goes on with it. Run this again." >&2
                ! claude_here || echo "        Until it passes, Claude is the safe choice." >&2
                give_work_to_claude
                exit 1
            fi
            # A turn would go on with it, so it goes.
            trap '' INT TERM HUP
            as_bot rm -rf "$LAUNCHER" "$VENDOR"
            echo "        A command got out of the sandbox of the Codex ea-bot had before, so it is removed." >&2
            echo "        Work that it started before this goes on until it ends. Restart the Mac to stop it at once." >&2
        fi
        trap - EXIT
        if claude_here; then
            echo "        ea-bot has no Codex now. If Codex is your choice, Claude does the work until ea-bot has it again." >&2
        else
            echo "        ea-bot has no Codex now, so the briefing, other scheduled work and chats stop until it has one." >&2
        fi
        give_work_to_claude
        echo "        To try Codex again, update macOS and Codex, then run this again." >&2
        exit 1
    fi
fi

echo "[codex] 3/4 login as ea-bot (a device code; open the link in any browser)"
if says_signed_in codex; then
    echo "  already logged in"
else
    as_bot codex login --device-auth
fi

echo "[codex] 4/4 probe"
as_bot sh -c "cd '$EA_BOT_HOME' && python3 '$BOT_TREE/preprocessor/codex_cli.py' probe"
# From here the program counts Codex as set up because ea-bot has it and is
# signed in to it. A record that said otherwise is dropped, so the choice
# between the models on the Settings page appears by itself. With Codex
# picked for the work it becomes the hosted model, unless one is chosen
# already, and a Claude that ea-bot never signed in to counts for nothing. A
# record that fails is said and never undoes the sign-in.
not_recorded() { echo "[codex] The list of models was not updated. To do it, run: $(printf '%q %q' "$PY" "$SCRIPT_DIR/preprocessor/model_routing.py") $1" >&2; }
routing set-up --look codex || not_recorded "set-up --look codex"
# With Claude alone picked before, Codex is now the second one. An install
# made before the question has no pick, whatever its older record of the
# program that ran setup says: there the one that does the work now goes on
# with it, and that is written down for the next run of this step.
if [ -z "$(models_picked "$HOME")" ]; then
    if claude_here && [ "$(models_now routing)" != Codex ]; then
        models_set_worker "$HOME" claude
    else
        models_set_worker "$HOME" codex
    fi || true
fi
models_add "$HOME" codex || true
if ! models_want_claude "$HOME" && [ "$(as_bot sh -c "$CLAUDE_LOGIN_LOOK" sh "$EA_BOT_HOME" 2>/dev/null)" = no ]; then
    routing set-up --remove claude || not_recorded "set-up --remove claude"
fi
if [ "$(models_worker "$HOME")" = codex ]; then
    routing set-hosted codex --if-not-chosen || not_recorded "set-hosted codex"
fi
if [ "$ON_MAC" = 1 ]; then
    printf '[codex] done. The harness: %q %q status\n' "$PY" "$SCRIPT_DIR/preprocessor/codex_harness.py"
else
    echo "[codex] done. The harness: python3 preprocessor/codex_harness.py status"
fi
if claude_here; then
    NOW="$(models_now routing)"
    echo "[codex] Claude and Codex are both set up.${NOW:+ $NOW does the work.} The web app's Settings page has the choice \"Claude or Codex\"."
else
    echo "[codex] The assistant works with Codex. You are done with this step."
    ! models_want_claude "$HOME" || printf '        To add Claude too, run: bash %q\n' "$SCRIPT_DIR/scripts/install/ea-bot-token.sh"
fi
