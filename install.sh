#!/usr/bin/env bash
#
# The one-command front door to Tacitus.
#
#   git clone https://github.com/arpg/tacitus.git ea-system && cd ea-system && ./install.sh
#   curl -fsSL https://raw.githubusercontent.com/arpg/tacitus/main/install.sh | bash
#
# Prints the banner and the product name, checks the prerequisites,
# installs Claude Code for the invoking user, clones the repository when
# it is not already here, installs the Python packages the way
# scripts/install/setup.sh does, and starts Claude Code in the checkout
# with the setup skill (.claude/skills/setup/SKILL.md) as the first
# message. The skill asks the setup questions one at a time and ends with
# scripts/ea-doctor.py green.
#
# Codex in place of Claude Code: with the Codex CLI on PATH and no Claude
# Code, it installs no Claude Code and starts the setup page
# (scripts/install/setup_web.py), which asks the same questions in a
# browser with no model behind it and ends with the steps left for the
# terminal. The pick is recorded in EA_HARNESS_FILE, and setup's "Claude
# or Codex" step starts from it.
#
#   --check       print the prerequisite table and exit 0 (all present) or 1
#   --no-launch   do everything but start setup; print the two commands to
#                 run by hand
#   --profile M   the mode, reviewer, assistant or collaborator: the setup
#                 skill starts with it as the answer to its first question
#                 (the old names email and review-only mean reviewer)
#   --harness H   claude or codex: the one setup runs on when both are
#                 installed (default claude); claude also installs Claude
#                 Code when only Codex is here
#   EA_HARNESS    the same as --harness (the flag wins)
#   EA_HARNESS_FILE where the pick is recorded (default:
#                 $HOME/.local/share/ea-system/harness)
#   EA_SRC        where to clone (default: $HOME/ea-system)
#   EA_REPO       the clone URL (default: the arpg/tacitus GitHub URL)
#   EA_PYTHON     the python3 to use when the first on PATH is too old
#   EA_BRAND_FILE a JSON file whose "product" key names the product (else
#                 config/brand.json in the checkout, else Tacitus)
#   NO_COLOR      set: no color, as when the output is not a terminal
#
# Runs under bash 3.2 (macOS ships it): no arrays, no line-to-array
# reads, no case-folding expansions. Every step says when it is already done, so a
# second run moves on. The prerequisite check uses shell builtins only, so
# it can name what is missing on a machine with almost nothing on PATH;
# python3 runs only once the check has found one new enough. Everything is
# wrapped in main so a piped run reads the whole script before it runs any
# of it.

set -eu
# The PATH the user's shell had, for the hand-off hint (the script adds
# ~/.local/bin to its own).
ORIG_PATH="$PATH"

MIN_PY_MAJOR=3
MIN_PY_MINOR=10
# The newest minor the requirements publish wheels for (ortools is the
# last to catch up); a newer interpreter fails pip on a package build.
MAX_PY_MINOR=14
DEFAULT_REPO="https://github.com/arpg/tacitus.git"
CLAUDE_INSTALLER="https://claude.ai/install.sh"
DEFAULT_PRODUCT="Tacitus"

MODE="install"
SETUP_PROFILE=""
SETUP_CMD="/setup"
# The program setup runs on: claude or codex (find_harness), the one the
# person asked for, and where each is.
HARNESS=""
HARNESS_PREF="${EA_HARNESS:-}"
CLAUDE_PATH=""
CODEX_PATH=""
PLATFORM=""
PLATFORM_NAME=""
PKG_HINT=""
PY=""
PY_VERSION=""
SRC=""
MISSING=0
PRODUCT="$DEFAULT_PRODUCT"
VERSION=""
SUMMARY_SHOWN=0
NL="
"

# Color only on a terminal, and never with NO_COLOR or a dumb terminal.
BOLD=""; DIM=""; GREEN=""; RED=""; YELLOW=""; RESET=""
setup_color() {
    if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-dumb}" != "dumb" ]; then
        BOLD="$(printf '\033[1m')"; DIM="$(printf '\033[2m')"
        GREEN="$(printf '\033[32m')"; RED="$(printf '\033[31m')"
        YELLOW="$(printf '\033[33m')"; RESET="$(printf '\033[0m')"
    fi
}

say()  { printf '%s\n' "$*"; }
# A heading: a blank line, then the words in bold.
heading() { printf '\n%s%s%s\n' "$BOLD" "$*" "$RESET"; }
# A tool on PATH or in /usr/bin: the hints stay right on a bare PATH.
have() { command -v "$1" >/dev/null 2>&1 || [ -x "/usr/bin/$1" ]; }
# One row of the prerequisite table: the state, the tool, what it says.
row()  {
    local color=""
    case "$1" in
        ok) color="$GREEN" ;;
        MISSING) color="$RED" ;;
        *) color="$YELLOW" ;;
    esac
    printf '  %s%-8s%s %-12s %s\n' "$color" "$1" "$RESET" "$2" "$3"
}
# The command that fixes a missing row, on the line under it.
fix()  { printf '  %-8s %-12s   %s\n' "" "" "$*"; }
die()  { printf '\ninstall.sh stopped: %s\n' "$*" >&2; exit 1; }

usage() {
    say "usage: install.sh [--check | --no-launch] [--profile reviewer|assistant|collaborator]"
    say "                  [--harness claude|codex]"
    say "  --check      print the prerequisite table; exit 0 when all are present"
    say "  --no-launch  install everything, then print the commands instead of starting setup"
    say "  --profile    the mode setup starts with: reviewer (no chat, reports only),"
    say "               assistant (one chat) or collaborator (a chat plus project rooms)"
    say "  --harness    the program setup runs on when Claude Code and Codex are both"
    say "               installed: claude (the default) or codex (also EA_HARNESS)"
}

# The program for --harness or EA_HARNESS: claude or codex.
set_harness() {
    case "$1" in
        claude|codex) HARNESS_PREF="$1" ;;
        *) usage >&2; exit 2 ;;
    esac
}

# The mode for --profile: one of the three, or an old name mapped with a
# note (preprocessor/ea_config.py LEGACY_PROFILES).
set_profile() {
    case "$1" in
        reviewer|assistant|collaborator) SETUP_PROFILE="$1" ;;
        email|review-only)
            SETUP_PROFILE="reviewer"
            say "--profile $1 is an old name: it is reviewer now." ;;
        *) usage >&2; exit 2 ;;
    esac
    SETUP_CMD="/setup --profile $SETUP_PROFILE"
}

# ── The banner and the name ─────────────────────────────────────────

# The inscription: plain ASCII, under 60 columns. The V is the Roman
# inscription letter.
banner() {
    say ""
    say "  ${DIM}============================================${RESET}"
    say "                 ${BOLD}T A C I T V S${RESET}"
    say "               sine ira et studio"
    say "  ${DIM}============================================${RESET}"
    say ""
}

# PRODUCT: the brand file's "product" key, as scripts/install/product_name.py
# reads and checks it (the check is preprocessor/brand.py's, the app's own),
# run with the python3 the check found. Before the checkout is here (a piped
# run's first pass) the name stays Tacitus; it is read again after the clone.
read_brand() {
    local name=""
    if [ -z "$PY" ] || [ -z "$SRC" ] || [ ! -f "$SRC/scripts/install/product_name.py" ]; then
        return 0
    fi
    name="$("$PY" -I "$SRC/scripts/install/product_name.py" 2>/dev/null)" || name=""
    if [ -n "$name" ]; then
        PRODUCT="$name"
    fi
}

# VERSION: the checkout's release, when git can name one. The Mac app has
# tags of its own, mac-helper-<source>.
read_version() {
    if [ -n "$SRC" ] && command -v git >/dev/null 2>&1; then
        VERSION="$(git -C "$SRC" describe --tags --match 'v[0-9]*' 2>/dev/null || true)"
    fi
}

introduce() {
    say "Setting up $PRODUCT on this computer."
    if [ "$PRODUCT" != "$DEFAULT_PRODUCT" ]; then
        if [ -n "$VERSION" ]; then
            say "Powered by Tacitus $VERSION."
        else
            say "Powered by Tacitus."
        fi
    fi
}

# ── Platform ────────────────────────────────────────────────────────

detect_platform() {
    # $OSTYPE is set by bash itself, so this needs no uname on PATH.
    case "${OSTYPE:-}" in
        linux*)  PLATFORM="linux"; PLATFORM_NAME="Linux" ;;
        darwin*) PLATFORM="macos"; PLATFORM_NAME="macOS" ;;
        *) die "this computer runs '${OSTYPE:-an unknown system}'. $PRODUCT runs on Linux and macOS (WSL2 is untested)." ;;
    esac
}

# The one install command for a missing tool on this machine.
pkg_hint() {
    # $1: the apt/dnf/pacman package name; $2: the Homebrew name
    if [ "$PLATFORM" = "macos" ]; then
        if have brew || [ -x /opt/homebrew/bin/brew ] || [ -x /usr/local/bin/brew ]; then
            say "brew install $2"
        else
            say "install Homebrew (https://brew.sh), then: brew install $2"
        fi
        return
    fi
    if have apt-get; then
        say "sudo apt-get install -y $1"
    elif have dnf; then
        say "sudo dnf install -y $1"
    elif have pacman; then
        say "sudo pacman -S --needed $1"
    else
        say "install '$1' with your package manager"
    fi
}

# ── Python ──────────────────────────────────────────────────────────

# "Python 3.12.3" -> 0 when at least MIN_PY_MAJOR.MIN_PY_MINOR; sets PY_VERSION.
py_version_ok() {
    local out major minor rest
    out="$("$1" --version 2>&1)" || return 1
    case "$out" in
        Python\ *) ;;
        *) return 1 ;;
    esac
    out="${out#Python }"
    major="${out%%.*}"
    rest="${out#*.}"
    minor="${rest%%.*}"
    case "$major$minor" in
        *[!0-9]*) return 1 ;;
    esac
    PY_VERSION="$out"
    [ "$major" -eq "$MIN_PY_MAJOR" ] || return 1
    if [ "$minor" -gt "$MAX_PY_MINOR" ]; then
        PY_TOO_NEW="$1 ($out)"
        return 1
    fi
    [ "$minor" -ge "$MIN_PY_MINOR" ]
}

# The first python3 that is new enough: EA_PYTHON, then the python3 on
# PATH (what scripts/install/setup.sh and run-agent.sh call), then versioned names and
# Homebrew's paths. On macOS Apple's /usr/bin/python3 is 3.9, so the
# Homebrew one is usually the answer.
find_python() {
    local c path
    PY=""
    # Homebrew's python@3.1x keeps an unversioned python3 in libexec/bin,
    # so that directory can go first on PATH for the scripts that call
    # `python3`.
    for c in "${EA_PYTHON:-}" python3 \
             /opt/homebrew/opt/python@3.13/libexec/bin/python3 /opt/homebrew/opt/python@3.12/libexec/bin/python3 \
             /usr/local/opt/python@3.13/libexec/bin/python3 /usr/local/opt/python@3.12/libexec/bin/python3 \
             python3.14 python3.13 python3.12 python3.11 python3.10 \
             /opt/homebrew/bin/python3 /usr/local/bin/python3; do
        [ -n "$c" ] || continue
        path="$(command -v "$c" 2>/dev/null)" || continue
        if py_version_ok "$path"; then
            PY="$path"
            return 0
        fi
    done
    return 1
}

# ── Claude Code or Codex ────────────────────────────────────────────

# HARNESS: the program setup runs on. Claude Code when it is installed;
# Codex when only Codex is; Claude Code, which this script installs, when
# neither is. With both, the one --harness names (default claude).
# --harness claude with only Codex here installs Claude Code; --harness
# codex with no Codex falls back to Claude Code, and the table says so.
find_harness() {
    CLAUDE_PATH="$(command -v claude 2>/dev/null || true)"
    if [ -z "$CLAUDE_PATH" ] && [ -x "$HOME/.local/bin/claude" ]; then
        CLAUDE_PATH="$HOME/.local/bin/claude"
    fi
    CODEX_PATH="$(command -v codex 2>/dev/null || true)"
    HARNESS=claude
    if [ -n "$CODEX_PATH" ]; then
        if [ "$HARNESS_PREF" = codex ]; then
            HARNESS=codex
        elif [ -z "$CLAUDE_PATH" ] && [ "$HARNESS_PREF" != claude ]; then
            HARNESS=codex
        fi
    fi
}

# The table's rows for Claude Code and Codex. Claude Code's native
# installer is a self-contained binary in ~/.local/bin, so node is not a
# prerequisite.
check_harness() {
    local v path what=", runs setup"
    [ "$HARNESS" = claude ] || what="; setup uses Codex"
    if path="$(command -v claude 2>/dev/null)"; then
        v="$(claude --version 2>/dev/null || true)"
        row ok "Claude Code" "${v%% *} ($path)$what"
    elif [ -n "$CLAUDE_PATH" ]; then
        if [ "$HARNESS" = claude ]; then what=""; fi
        row ok "Claude Code" "$CLAUDE_PATH (not on PATH yet; this script adds it)$what"
    elif [ "$HARNESS" = codex ]; then
        row skip "Claude Code" "not installed, and setup does not need it"
    elif [ "$HARNESS_PREF" = codex ]; then
        row "to do" "Claude Code" "not installed yet; this script installs it, since Codex is not here either"
    elif [ -n "$CODEX_PATH" ]; then
        row "to do" "Claude Code" "not installed yet; this script installs it (--harness claude)"
    else
        row "to do" "Claude Code" "not installed yet; this script installs it. An installed Codex would also do."
    fi
    if [ -n "$CODEX_PATH" ]; then
        v="$("$CODEX_PATH" --version 2>/dev/null || true)"
        v="${v##* }"
        if [ "$HARNESS" = codex ]; then
            what="runs setup in place of Claude Code"
        else
            what="also here; setup uses Claude Code (--harness codex picks Codex)"
        fi
        row ok Codex "${v:+$v }($CODEX_PATH), $what"
    elif [ "$HARNESS_PREF" = codex ]; then
        row "not here" Codex "--harness codex asks for it, and it is not installed"
    fi
}

# What a Codex install means, in plain words, under the table.
harness_words() {
    [ "$HARNESS" = codex ] || return 0
    say ""
    if [ -n "$CLAUDE_PATH" ]; then
        say "Setup will use Codex, as --harness codex asks: it opens a page in your"
        say "browser that needs no AI in place of a Claude Code session, and the page"
        say "ends with the steps left for this terminal."
    else
        say "Setup will use Codex. Claude Code is not installed, and this script does"
        say "not install it: setup opens a page in your browser that needs no AI,"
        say "and the page ends with the steps left for this terminal."
    fi
    if [ "$PLATFORM" = "linux" ]; then
        say "Setup then signs $PRODUCT's own account in to Codex, which does the work."
        say "Reading mail and writing replies stay on Claude, so that account still"
        say "gets a Claude Code of its own and a Claude login."
    else
        say "On macOS Claude still does the work (the Codex step runs on Linux only):"
        say "$PRODUCT's own account gets a Claude Code of its own and a Claude login."
    fi
}

# The pick, one word, for setup's "Claude or Codex" step
# (scripts/install/owner_steps.py recorded_harness reads it).
record_harness() {
    local file="${EA_HARNESS_FILE:-$HOME/.local/share/ea-system/harness}"
    if mkdir -p "$(dirname "$file")" 2>/dev/null && printf '%s\n' "$HARNESS" > "$file" 2>/dev/null; then
        say "  Recorded for setup: $HARNESS ($file)."
    else
        say "  Could not record the pick in $file; setup asks instead."
    fi
}

# ── The prerequisite table ──────────────────────────────────────────

check_prereqs() {
    local v path hint sudo_bin
    heading "What this computer already has ($PLATFORM_NAME)"

    if path="$(command -v git 2>/dev/null)"; then
        v="$(git --version 2>/dev/null || true)"
        row ok git "${v#git version }, to download the code"
    else
        if [ "$PLATFORM" = "macos" ]; then hint="xcode-select --install"; else hint="$(pkg_hint git git)"; fi
        row MISSING git "downloads the code. To install it, type:"
        fix "$hint"
        MISSING=$((MISSING + 1))
    fi

    if path="$(command -v curl 2>/dev/null)"; then
        v="$(curl --version 2>/dev/null || true)"
        v="${v#curl }"
        row ok curl "${v%% *}, to download Claude Code"
    else
        row MISSING curl "downloads Claude Code. To install it, type:"
        fix "$(pkg_hint curl curl)"
        MISSING=$((MISSING + 1))
    fi

    if [ -n "$PY" ]; then
        row ok python3 "$PY_VERSION ($PY), to run setup"
        if "$PY" -m pip --version >/dev/null 2>&1; then
            row ok pip "to install the Python packages"
        else
            if [ "$PLATFORM" = "macos" ]; then
                hint="$PY -m ensurepip --upgrade"
            else
                hint="$(pkg_hint python3-pip python)"
            fi
            row MISSING pip "installs the Python packages. To install it, type:"
            fix "$hint"
            MISSING=$((MISSING + 1))
        fi
    else
        if [ "$PLATFORM" = "macos" ]; then
            hint="$(pkg_hint python3 python@3.12) (Apple's /usr/bin/python3 is too old)"
        else
            hint="$(pkg_hint "python3 python3-pip" python)"
        fi
        if [ -n "${PY_TOO_NEW:-}" ]; then
            row MISSING python3 "runs setup; it must be 3.$MIN_PY_MINOR to 3.$MAX_PY_MINOR, and $PY_TOO_NEW is newer than the requirements support. To install one, type:"
        else
            row MISSING python3 "runs setup; it must be 3.$MIN_PY_MINOR to 3.$MAX_PY_MINOR. To install it, type:"
        fi
        fix "$hint"
        MISSING=$((MISSING + 1))
    fi

    # The setup skill creates the ea-bot service account with sudo. A
    # password prompt later is fine; no sudo at all is not.
    sudo_bin="$(command -v sudo 2>/dev/null || true)"
    if [ -z "$sudo_bin" ] && [ -x /usr/bin/sudo ]; then
        sudo_bin=/usr/bin/sudo
    fi
    if [ -n "$sudo_bin" ]; then
        if "$sudo_bin" -n true 2>/dev/null; then
            row ok sudo "works without a password"
        else
            # A password prompt later is fine; the account must have the
            # right, which membership of the admin group shows without asking.
            case " $(id -nG 2>/dev/null) " in
                *" sudo "*|*" wheel "*|*" admin "*)
                    row ok sudo "asks for your password later, when setup needs it" ;;
                *)
                    row MISSING sudo "your account cannot use sudo, which setup needs to create the assistant's own user account."
                    fix "Ask an administrator to add you to the sudo (or wheel) group."
                    MISSING=$((MISSING + 1)) ;;
            esac
        fi
    else
        row MISSING sudo "setup needs it to create the assistant's own user account. As root, type:"
        fix "$(pkg_hint sudo sudo | sed 's/^sudo //'), then add your account to the sudo (or wheel) group"
        MISSING=$((MISSING + 1))
    fi

    check_harness

    say ""
    if [ "$MISSING" -gt 0 ]; then
        if [ "$MISSING" -eq 1 ]; then
            say "${RED}1 thing is missing.${RESET} Type the command under it, then run install.sh again."
        else
            say "${RED}$MISSING things are missing.${RESET} Type the commands under them, then run install.sh again."
        fi
        return 1
    fi
    say "${GREEN}Everything setup needs is here.${RESET}"
    harness_words
    return 0
}

# The steps that stay the person's own for the chosen mode, from the list
# setup itself reads (scripts/install/owner_steps.py). Printed once, when
# a checkout and a python3 are here.
owner_summary() {
    local out
    [ "$SUMMARY_SHOWN" = 0 ] && [ -n "$PY" ] && [ -n "$SRC" ] \
        && [ -f "$SRC/scripts/install/owner_steps.py" ] || return 0
    if [ -n "$SETUP_PROFILE" ]; then
        out="$("$PY" -I "$SRC/scripts/install/owner_steps.py" summary --mode "$SETUP_PROFILE" --platform "$PLATFORM" --harness "$HARNESS" 2>/dev/null)" || out=""
    else
        out="$("$PY" -I "$SRC/scripts/install/owner_steps.py" summary --platform "$PLATFORM" --harness "$HARNESS" 2>/dev/null)" || out=""
    fi
    [ -n "$out" ] || return 0
    SUMMARY_SHOWN=1
    heading "${out%%"$NL"*}"
    say "${out#*"$NL"}"
}

# ── Steps ───────────────────────────────────────────────────────────

# Step 1: the program setup runs on, and the pick recorded for setup.
install_harness() {
    export PATH="$HOME/.local/bin:$PATH"
    if [ "$HARNESS" = codex ]; then
        heading "Step 1 of 3: Codex, in place of Claude Code"
        say "  Codex: already installed ($CODEX_PATH). Setup needs no Claude Code."
        say "  This needs no password."
    else
        install_claude
    fi
    record_harness
}

install_claude() {
    heading "Step 1 of 3: Claude Code, the program that runs setup"
    if command -v claude >/dev/null 2>&1; then
        say "  Claude Code: already installed ($(command -v claude))."
        return 0
    fi
    say "  Installing it for ${USER:-you} in ~/.local/bin, from claude.ai."
    say "  This needs no password."
    # Downloaded to a file and run from it: `curl | bash </dev/null` would
    # hand bash /dev/null as its script and leave curl writing to a closed pipe.
    inst="$(mktemp "${TMPDIR:-/tmp}/claude-install.XXXXXX")"
    if ! curl -fsSL "$CLAUDE_INSTALLER" -o "$inst"; then
        rm -f "$inst"
        die "could not download the Claude Code installer from $CLAUDE_INSTALLER. Check this computer's internet connection, then run install.sh again."
    fi
    if ! bash "$inst" </dev/null; then
        rm -f "$inst"
        die "the Claude Code installer failed (its own message is above). Run it yourself with: curl -fsSL $CLAUDE_INSTALLER | bash"
    fi
    rm -f "$inst"
    if ! command -v claude >/dev/null 2>&1; then
        die "the Claude Code installer finished, but 'claude' is not in $HOME/.local/bin. See https://claude.ai/claude-code"
    fi
    say "  Claude Code: installed ($(command -v claude))."
    say "  If a new terminal cannot find it, add \$HOME/.local/bin to PATH."
}

is_checkout() { [ -f "$1/scripts/install/setup.sh" ] && [ -d "$1/preprocessor" ]; }

# SRC: the checkout this script is in, the checkout the user is standing
# in, or the one at EA_SRC. Clones nothing; SRC_WHERE says which.
SRC_WHERE=""
locate_src() {
    local here top
    if [ -n "${BASH_SOURCE:-}" ] && [ -f "${BASH_SOURCE:-}" ]; then
        here="$(cd "$(dirname "${BASH_SOURCE:-}")" && pwd)"
        if is_checkout "$here"; then
            SRC="$here"; SRC_WHERE="this folder"
            return 0
        fi
    fi
    if is_checkout "$PWD"; then
        SRC="$PWD"; SRC_WHERE="the current folder"
        return 0
    fi
    if top="$(git rev-parse --show-toplevel 2>/dev/null)" && is_checkout "$top"; then
        SRC="$top"; SRC_WHERE="the repository around the current folder"
        return 0
    fi
    if is_checkout "${EA_SRC:-$HOME/ea-system}"; then
        SRC="${EA_SRC:-$HOME/ea-system}"; SRC_WHERE="downloaded before"
        return 0
    fi
    SRC=""
    return 1
}

find_or_clone_src() {
    local dest repo
    heading "Step 2 of 3: the code"
    if [ -n "$SRC" ]; then
        say "  Checkout: already here at $SRC ($SRC_WHERE)."
        return 0
    fi
    dest="${EA_SRC:-$HOME/ea-system}"
    repo="${EA_REPO:-$DEFAULT_REPO}"
    if [ -e "$dest" ]; then
        die "$dest already exists and is not a checkout of the code. Move it, or set EA_SRC to another folder and run install.sh again."
    fi
    say "  Downloading it from $repo to $dest."
    say "  This needs no password."
    if ! git clone "$repo" "$dest" </dev/null; then
        die "could not download the code from $repo (git's message is above). Check this computer's internet connection and run install.sh again. For a fork, set EA_REPO to its clone URL."
    fi
    SRC="$dest"
    say "  Checkout: downloaded to $SRC."
}

# The same step as scripts/install/setup.sh: the packages go into the
# python3 the scripts call. The files are requirements.txt, and
# requirements-slack.txt for an install whose chat already runs on Slack (a
# run on an existing install; scripts/install/install_plan.py decides, and
# a new install starts on the web chat, which needs none). The probe asks
# for every package those files name, so a second run skips pip and a new
# requirement runs it. It runs without -I: pip's user site-packages must count.
install_python_packages() {
    heading "Step 3 of 3: the Python packages"
    local req_files=("$SRC/requirements.txt") req
    if [ -f "$SRC/scripts/install/install_plan.py" ]; then
        while IFS= read -r req; do
            if [ -n "$req" ] && [ "${req##*/}" != requirements.txt ]; then
                req_files+=("$req")
            fi
        done < <("$PY" "$SRC/scripts/install/install_plan.py" requirements \
                     --config "${EA_DIR:-$HOME/.ea}/config/ea-config.json" \
                     --private-dir "${EA_PRIVATE_DIR:-$HOME/.ea-private}" 2>/dev/null </dev/null || true)
    fi
    if "$PY" -c '
import importlib.metadata as md, re, sys
for path in sys.argv[1:]:
    for line in open(path, encoding="utf-8"):
        name = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", line.split("#", 1)[0])
        if name:
            md.version(name.group(1))
' "${req_files[@]}" >/dev/null 2>&1; then
        say "  Python packages: already installed."
        return 0
    fi
    say "  Installing the packages in requirements.txt into $PY."
    if [ "${#req_files[@]}" -gt 1 ]; then
        say "  The chat runs on Slack: Slack's packages too (requirements-slack.txt)."
    fi
    say "  This takes a few minutes and needs no password."
    # PEP 668: the flag goes only to an externally managed interpreter, and
    # pip runs once, so a failure shows its own error, not the refusal.
    # The scripts pip warns are "not on PATH" are never run by name.
    pip_flags="--no-warn-script-location"
    if "$PY" -c 'import os, sys, sysconfig; sys.exit(0 if os.path.exists(os.path.join(sysconfig.get_path("stdlib"), "EXTERNALLY-MANAGED")) else 1)' 2>/dev/null; then
        pip_flags="$pip_flags --break-system-packages"
    fi
    local pip_reqs=() f
    for f in "${req_files[@]}"; do
        pip_reqs+=(-r "$f")
    done
    if ! "$PY" -m pip install $pip_flags "${pip_reqs[@]}" </dev/null; then
        die "pip could not install the Python packages into $PY ($("$PY" -V 2>&1)). The lines above name the package. The usual cause is a Python newer than the packages support: install Python 3.12 and run install.sh again."
    fi
    say "  Python packages: installed."
}

# The scripts call `python3`; when the one that qualified is elsewhere,
# its directory goes first on PATH for the session this script starts.
prefer_python() {
    local on_path
    on_path="$(command -v python3 2>/dev/null || true)"
    if [ "$on_path" != "$PY" ]; then
        # A shim directory whose python3 is the chosen one: the directory
        # of a versioned binary (python3.12) may hold a different python3.
        shim="$HOME/.local/share/ea-system/bin"
        mkdir -p "$shim"
        ln -sf "$PY" "$shim/python3"
        export PATH="$shim:$PATH"
        say "  Setup uses the Python at $PY (first on PATH for this session, through $shim)."
    fi
}

what_next() {
    say "  Setup opens a page with its questions. Answer them in your browser,"
    say "  on your phone, or here in the terminal, one at a time."
    say "  Setup says before each step that needs your password."
}

# The setup page listens on this machine's tailnet address when it has
# one, so a phone or laptop on the tailnet can open it; else on loopback.
PAGE_BIND=""
page_bind() {
    local ts ip=""
    ts="$(command -v tailscale 2>/dev/null || true)"
    if [ -z "$ts" ] && [ -x /usr/bin/tailscale ]; then ts=/usr/bin/tailscale; fi
    if [ -n "$ts" ]; then
        ip="$("$ts" ip -4 2>/dev/null || true)"
        ip="${ip%%"$NL"*}"
    fi
    case "$ip" in
        100.*) PAGE_BIND="$ip" ;;
        *) PAGE_BIND="" ;;
    esac
}

what_next_page() {
    say "  The setup page asks its questions in your browser, one screen per topic."
    say "  When you press Done, it lists the steps left for this terminal, in order,"
    say "  each with the line to type and why."
    if [ -n "$PAGE_BIND" ]; then
        say "  It listens on this machine's tailnet address, so your phone or laptop"
        say "  on the tailnet can open it too."
    else
        say "  No browser on this machine? From your laptop, type"
        say "  ssh -L 8480:127.0.0.1:8480 <this machine>, then open the address it prints."
    fi
    if [ -n "$SETUP_PROFILE" ]; then
        say "  Pick $SETUP_PROFILE on its first screen (the page asks the mode itself)."
    fi
}

# Codex in place of Claude Code: the setup page, which needs no model.
launch_page() {
    local args=""
    page_bind
    [ -z "$PAGE_BIND" ] || args=" --bind $PAGE_BIND"
    if [ "$MODE" = "no-launch" ]; then
        heading "Ready. To finish the install, run:"
        say "  cd $SRC"
        say "  $PY scripts/install/setup_web.py$args"
        say ""
        what_next_page
        exit 0
    fi
    heading "What happens next"
    what_next_page
    say ""
    say "Starting the setup page..."
    if [ -n "$PAGE_BIND" ]; then
        exec "$PY" scripts/install/setup_web.py --bind "$PAGE_BIND"
    fi
    exec "$PY" scripts/install/setup_web.py
}

launch() {
    cd "$SRC"
    if [ "$HARNESS" = codex ]; then
        launch_page
    fi
    if [ "$MODE" = "no-launch" ]; then
        heading "Ready. To finish the install, run:"
        case ":$ORIG_PATH:" in
            *":$HOME/.local/bin:"*) ;;
            *) say "  export PATH=\"\$HOME/.local/bin:\$PATH\"   # and add it to your shell profile" ;;
        esac
        say "  cd $SRC"
        say "  claude \"$SETUP_CMD\""
        say ""
        say "  If Claude Code asks you to sign in, use your Claude Pro or Max account."
        what_next
        exit 0
    fi
    heading "What happens next"
    say "  Claude Code starts here and runs setup. If it asks you to sign in,"
    say "  use your Claude Pro or Max account."
    what_next
    say ""
    say "Starting Claude Code with the setup skill..."
    # A piped run has the script on stdin; the session needs the terminal.
    if [ ! -t 0 ] && [ -r /dev/tty ]; then
        exec claude "$SETUP_CMD" </dev/tty
    fi
    exec claude "$SETUP_CMD"
}

main() {
    if [ -n "$HARNESS_PREF" ]; then
        set_harness "$HARNESS_PREF"
    fi
    while [ $# -gt 0 ]; do
        case "$1" in
            --check) MODE="check" ;;
            --no-launch) MODE="no-launch" ;;
            --profile)
                [ $# -ge 2 ] || { usage >&2; exit 2; }
                set_profile "$2"
                shift ;;
            --profile=*) set_profile "${1#--profile=}" ;;
            --harness)
                [ $# -ge 2 ] || { usage >&2; exit 2; }
                set_harness "$2"
                shift ;;
            --harness=*) set_harness "${1#--harness=}" ;;
            -h|--help) usage; exit 0 ;;
            *) usage >&2; exit 2 ;;
        esac
        shift
    done
    setup_color
    banner
    # The python3 the check reports, found first so the brand file can be
    # read before the table; no python3 runs until one qualifies.
    find_python || true
    locate_src || true
    read_brand
    read_version
    introduce
    detect_platform
    find_harness
    if ! check_prereqs; then
        [ "$MODE" = "check" ] && owner_summary
        exit 1
    fi
    owner_summary
    if [ "$MODE" = "check" ]; then
        say ""
        say "This was only a check: nothing was installed. To install, run install.sh without --check."
        exit 0
    fi
    install_harness
    find_or_clone_src
    read_brand
    owner_summary
    install_python_packages
    prefer_python
    launch
}

{
    main "$@"
    exit $?
}
