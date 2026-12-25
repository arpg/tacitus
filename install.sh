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
# Claude, Codex or both: the assistant works with either one alone. The
# script looks for each program and its sign-in. One of them here and it is
# the pick, with no question; both here and it asks one question (a run
# with no terminal takes Claude and says how to change it). With Codex in
# place of Claude Code it installs no Claude Code and starts the setup page
# (scripts/install/setup_web.py), which asks the same questions in a
# browser with no model behind it and ends with the steps left for the
# terminal. The answer is recorded in EA_MODELS_FILE, and the one that does
# the work in EA_HARNESS_FILE; every later step follows them.
#
#   --check       print the prerequisite table and exit 0 (all present) or 1
#   --no-launch   do everything but start setup; print the two commands to
#                 run by hand
#   --profile M   the mode, reviewer, assistant or collaborator: the setup
#                 skill starts with it as the answer to its first question
#                 (the old names email and review-only mean reviewer)
#   --models M    claude, codex or both: what the assistant works with, so
#                 nothing is asked. claude installs Claude Code when it is
#                 not here; codex and both need Codex installed
#   --harness H   claude or codex: the one that does the work. Alone it also
#                 means --models H; with --models both it picks one of the
#                 two (default claude)
#   EA_HARNESS    the same as --harness (the flag wins)
#   EA_HARNESS_FILE where the one that does the work is recorded (default:
#                 $HOME/.local/share/ea-system/harness)
#   EA_MODELS_FILE  where the answer is recorded, "claude", "codex" or
#                 "claude codex" (default: $HOME/.local/share/ea-system/models)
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
INSTALL_URL="https://raw.githubusercontent.com/arpg/tacitus/main/install.sh"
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
# What the assistant works with: "claude", "codex" or "claude codex"
# (pick_models), what --models and --harness asked for, how the pick was
# made (asked, recorded, only, signed-in, answered, default) and whether
# one question is left.
MODELS=""
MODELS_PREF=""
HARNESS_FLAG=""
PICKED=""
ASK_MODELS=0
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

# The command that starts this script again in the way that works here: from
# the checkout it is in, by the checkout's path from another folder, and
# from the web when the script came down a pipe and nothing is on the disk.
# $1: claude, codex or both, for another answer than this run's.
again() {
    local args="" models="${1:-}"
    if [ -n "$models" ]; then
        args=" --models $models"
    elif [ -n "$MODELS_PREF" ]; then
        models="$MODELS_PREF"
        [ "$models" != "claude codex" ] || models="both"
        args=" --models $models"
    fi
    if [ -n "$HARNESS_PREF" ]; then
        case "$models" in ""|both) args="$args --harness $HARNESS_PREF" ;; esac
    fi
    [ -z "$SETUP_PROFILE" ] || args="$args --profile $SETUP_PROFILE"
    if [ -z "$SRC" ] || [ ! -f "$SRC/install.sh" ]; then
        say "curl -fsSL $INSTALL_URL | bash${args:+ -s --$args}"
    elif [ "$SRC" = "$PWD" ]; then
        say "./install.sh$args"
    else
        say "bash $(printf '%q' "$SRC/install.sh")$args"
    fi
}

usage() {
    say "usage: install.sh [--check | --no-launch] [--profile reviewer|assistant|collaborator]"
    say "                  [--models claude|codex|both] [--harness claude|codex]"
    say "  --check      print the prerequisite table; exit 0 when all are present"
    say "  --no-launch  install everything, then print the commands instead of starting setup"
    say "  --profile    the mode setup starts with: reviewer (no chat, reports only),"
    say "               assistant (one chat) or collaborator (a chat plus project rooms)"
    say "  --models     the AI the assistant works with: claude, codex or both"
    say "  --harness    the one that does the work, claude or codex; without --models it"
    say "               is also the only one (also EA_HARNESS)"
}

# The program for --harness or EA_HARNESS: claude or codex.
set_harness() {
    case "$1" in
        claude|codex) HARNESS_PREF="$1" ;;
        *) usage >&2; exit 2 ;;
    esac
}

# The answer for --models.
set_models() {
    case "$1" in
        claude|codex) MODELS_PREF="$1" ;;
        both) MODELS_PREF="claude codex" ;;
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

# ── Claude, Codex or both ───────────────────────────────────────────

uses() { case " $MODELS " in *" $1 "*) return 0 ;; *) return 1 ;; esac; }

# Whether this account has signed in to Claude Code or Codex, from the
# files their sign-ins leave. No program runs.
claude_signed_in() {
    local conf="$HOME/.claude.json" text=""
    [ -z "${CLAUDE_CONFIG_DIR:-}" ] || conf="$CLAUDE_CONFIG_DIR/.claude.json"
    [ ! -f "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/.credentials.json" ] || return 0
    if [ -r "$conf" ]; then text="$(<"$conf")"; fi
    case "$text" in *'"oauthAccount"'*) return 0 ;; esac
    return 1
}
codex_signed_in() { [ -f "${CODEX_HOME:-$HOME/.codex}/auth.json" ]; }

# The answer an earlier run recorded, when it is one of the three.
recorded_models() {
    local file="${EA_MODELS_FILE:-$HOME/.local/share/ea-system/models}" word=""
    if [ -r "$file" ]; then word="$(<"$file")"; fi
    case "$word" in claude|codex|"claude codex") printf '%s' "$word" ;; esac
}

# The one that does the work when both are used: --harness, else the one
# recorded with an earlier answer, also when --models adds the other one to
# it, else Claude. The file alone, with no answer beside it, names only the
# program that ran setup.
worker_of_both() {
    local file="${EA_HARNESS_FILE:-$HOME/.local/share/ea-system/harness}" word=""
    word="$HARNESS_PREF"
    if [ -z "$word" ] && [ -n "$(recorded_models)" ] && [ -r "$file" ]; then word="$(<"$file")"; fi
    if [ "$word" = codex ]; then HARNESS=codex; else HARNESS=claude; fi
}

use_models() {
    MODELS="$1"
    PICKED="$2"
    case "$MODELS" in
        claude|codex) HARNESS="$MODELS" ;;
        *) worker_of_both ;;
    esac
}

# MODELS and HARNESS. The person's own word comes first (a flag, then the
# answer of an earlier run), then what is here: one program is the pick,
# and with two the one with a sign-in. Two alike, or none at all, leave one
# question (ask_models), with Claude as the answer when nobody can be asked.
pick_models() {
    local before=""
    CLAUDE_PATH="$(command -v claude 2>/dev/null || true)"
    if [ -z "$CLAUDE_PATH" ] && [ -x "$HOME/.local/bin/claude" ]; then
        CLAUDE_PATH="$HOME/.local/bin/claude"
    fi
    CODEX_PATH="$(command -v codex 2>/dev/null || true)"
    if [ -z "$CODEX_PATH" ] && [ -x "$HOME/.local/bin/codex" ]; then
        CODEX_PATH="$HOME/.local/bin/codex"
    fi
    if [ -n "$MODELS_PREF" ]; then
        use_models "$MODELS_PREF" asked
        return 0
    elif [ -n "$HARNESS_PREF" ]; then
        use_models "$HARNESS_PREF" asked
        return 0
    fi
    before="$(recorded_models)"
    case "$before" in *codex*) [ -n "$CODEX_PATH" ] || before="" ;; esac
    if [ -n "$before" ]; then
        use_models "$before" recorded
    elif [ -n "$CLAUDE_PATH" ] && [ -z "$CODEX_PATH" ]; then
        use_models claude only
    elif [ -n "$CODEX_PATH" ] && [ -z "$CLAUDE_PATH" ]; then
        use_models codex only
    elif [ -n "$CODEX_PATH" ] && claude_signed_in && ! codex_signed_in; then
        use_models claude signed-in
    elif [ -n "$CODEX_PATH" ] && codex_signed_in && ! claude_signed_in; then
        use_models codex signed-in
    else
        use_models claude default
        ASK_MODELS=1
    fi
}

# One line from the person into ANSWER, also when the script itself comes
# on standard input (curl | bash).
ANSWER=""
can_ask() {
    [ -t 1 ] || return 1
    [ -t 0 ] || { : </dev/tty; } 2>/dev/null
}
read_answer() {
    ANSWER=""
    if [ -t 0 ]; then
        IFS= read -r ANSWER
    else
        IFS= read -r ANSWER </dev/tty
    fi
}

# The one question, only for a person whose programs do not answer it.
ask_models() {
    [ "$ASK_MODELS" = 1 ] || return 0
    if ! can_ask; then
        say ""
        say "$PRODUCT will work with Claude. To use Codex, or both (both in place of codex), run:"
        say "  $(again codex)"
        return 0
    fi
    heading "Which AI does the work?"
    if [ -z "$CODEX_PATH" ]; then
        say "  $PRODUCT needs an AI to read, write and answer with. It works with Claude"
        say "  or with Codex, on a plan you already pay for. Neither is on this computer."
        say ""
        say "    1  Claude  (a Claude Pro or Max plan; this script installs Claude Code)"
        say "    2  Codex   (a ChatGPT plan; you install Codex first, with one command)"
    else
        say "  Claude Code and Codex are both on this computer. $PRODUCT can work with"
        say "  one of them or with both. You can add the other one later."
        say ""
        say "    1  Claude  (your Claude Pro or Max plan)"
        say "    2  Codex   (your ChatGPT plan)"
        say "    3  Both, and Claude does the work"
        say "    4  Both, and Codex does the work"
    fi
    while :; do
        printf '\n  Type a number and press Enter (Enter alone means 1): '
        if ! read_answer; then say ""; ANSWER=1; fi
        case "$ANSWER" in
            ""|1) use_models claude answered; return 0 ;;
            2)
                use_models codex answered
                [ -n "$CODEX_PATH" ] || codex_first
                return 0 ;;
            3|4)
                if [ -n "$CODEX_PATH" ]; then
                    if [ "$ANSWER" = 4 ]; then HARNESS_PREF=codex; else HARNESS_PREF=claude; fi
                    use_models "claude codex" answered
                    return 0
                fi ;;
        esac
        say "  Please type one of the numbers above."
    done
}

# How Codex gets on this computer. npm puts it beside itself, so an npm in
# a folder of the person's own needs no sudo and the system's needs one.
codex_hint() {
    local npm=""
    if [ "$PLATFORM" = "macos" ]; then
        if have brew || [ -x /opt/homebrew/bin/brew ] || [ -x /usr/local/bin/brew ]; then
            say "brew install --cask codex"
        else
            say "install Homebrew (https://brew.sh), then: brew install --cask codex"
        fi
    elif have npm; then
        npm="$(command -v npm 2>/dev/null)" || npm="/usr/bin/npm"
        if [ -w "${npm%/*}" ]; then
            say "npm install -g @openai/codex"
        else
            say "sudo npm install -g @openai/codex"
        fi
    else
        say "$(pkg_hint npm npm), then: sudo npm install -g @openai/codex"
    fi
}
codex_first() {
    say ""
    say "  Codex is not on this computer yet. Do these three things, in this order:"
    say "    1. Install it:            $(codex_hint)"
    say "    2. Sign in to it:         codex login"
    say "       With no screen here:   codex login --device-auth"
    say "    3. Start this again:"
    say "       $(again codex)"
    say "  Nothing was installed."
    exit 1
}

# The table's rows for Claude Code and Codex. Claude Code's native
# installer is a self-contained binary in ~/.local/bin, so node is not a
# prerequisite.
check_harness() {
    local v path what=", runs setup"
    if [ "$ASK_MODELS" = 1 ] && [ -n "$CODEX_PATH" ]; then
        what=""
    elif ! uses claude; then
        what="; not used, since the pick is Codex"
    elif [ "$HARNESS" != claude ]; then
        what="; setup uses Codex"
    fi
    if path="$(command -v claude 2>/dev/null)"; then
        v="$(claude --version 2>/dev/null || true)"
        row ok "Claude Code" "${v%% *} ($path)$what"
    elif [ -n "$CLAUDE_PATH" ]; then
        if [ "$what" = ", runs setup" ]; then what=""; fi
        row ok "Claude Code" "$CLAUDE_PATH (not on PATH yet; this script adds it)$what"
    elif ! uses claude; then
        row skip "Claude Code" "not installed, and $PRODUCT does not need it"
    elif [ -n "$CODEX_PATH" ]; then
        row "to do" "Claude Code" "not installed yet; this script installs it, as you asked"
    else
        row "to do" "Claude Code" "not installed yet; this script installs it. An installed Codex would also do."
    fi
    if [ -n "$CODEX_PATH" ]; then
        v="$("$CODEX_PATH" --version 2>/dev/null || true)"
        v="${v##* }"
        if [ "$ASK_MODELS" = 1 ]; then
            what=""
        elif [ "$HARNESS" = codex ]; then
            what=", does the work"
        elif uses codex; then
            what=", ready beside Claude; Claude does the work"
        else
            what="; not used, since the pick is Claude"
        fi
        row ok Codex "${v:+$v }($CODEX_PATH)$what"
    elif uses codex; then
        row MISSING Codex "you asked for Codex, and it is not installed. To install it, type:"
        fix "$(codex_hint)"
        MISSING=$((MISSING + 1))
    fi
}

# What does not come with Codex alone, one line each. The same list is
# CODEX_ALONE in scripts/install/owner_steps.py and in docs/SETUP.md,
# "Claude or Codex".
codex_alone() {
    cat <<'LIST'
Plugins that run on a schedule and have Claude write their post do not run. Plugins you use in the chat, and those that need no AI, do.
Connections you made in a Claude account do not come along. Gmail, Google Calendar and Google Drive work through a Google sign-in of their own.
No second AI takes over. When Codex fails or your plan reaches its limit, the work stops until Codex is back.
Talking to the assistant in a terminal window, in place of the chat, needs Claude. The reviewer mode has no chat, so there you cannot ask it anything: pick the assistant mode if you want to.
The Docker install works with Claude only. The normal install works with Codex.
LIST
}

# A file of the code, as a command names it from this folder. A piped run
# downloads the code after this, to ~/ea-system.
in_checkout() {
    if [ -n "$SRC" ] && [ "$SRC" = "$PWD" ]; then
        say "$1"
    elif [ -n "$SRC" ]; then
        printf '%q\n' "$SRC/$1"
    else
        printf '%q\n' "${EA_SRC:-$HOME/ea-system}/$1"
    fi
}

# Text from standard input as a list, wrapped with builtins only.
bullets() {
    local line word out
    while IFS= read -r line; do
        out="  -"
        for word in $line; do
            if [ $((${#out} + ${#word})) -gt 74 ]; then
                say "$out"
                out="   "
            fi
            out="$out $word"
        done
        say "$out"
    done
}

# What the pick means, in plain words, before anything is installed. An
# install with Claude and no Codex in sight needs no words.
harness_words() {
    local which="Claude" other="codex"
    [ "$MODELS" != claude ] || { [ -n "$CODEX_PATH" ] && [ "$PICKED" != default ]; } || return 0
    case "$MODELS" in
        codex) which="Codex"; other="claude" ;;
        "claude codex") which="Claude and Codex"; other="" ;;
    esac
    heading "$PRODUCT works with $which"
    case "$PICKED" in
        recorded) say "  This is what you picked before." ;;
        only) say "  It is the one that is on this computer." ;;
        signed-in) say "  Both programs are on this computer, and you are signed in to this one only." ;;
    esac
    if [ -z "$other" ]; then
        if [ "$HARNESS" = codex ]; then which="Codex"; else which="Claude"; fi
        say "  $which does the work. Settings has the choice between the two at any time."
    elif [ "$PICKED" != answered ]; then
        say "  To use the other one instead, run:"
        say "    $(again "$other")"
        say "  To use both, run:"
        say "    $(again both)"
    fi
    if [ "$MODELS" = codex ]; then
        heading "What you do not get with Codex alone"
        codex_alone | bullets
        say "  To add Claude later, run one command: bash $(in_checkout scripts/install/ea-bot-token.sh)"
    fi
    uses codex || return 0
    heading "You sign in to Codex twice"
    say "  Both times you use your own ChatGPT account."
    say "  - Once in your own account on this computer. This Codex sorts your mail, so"
    say "    the text of your mail stays with your account."
    say "  - Once for $PRODUCT, which has an account of its own on this computer. That"
    say "    Codex answers you in the chat and does the scheduled work. It is separate,"
    say "    so it cannot open your files or use your sign-in."
    if codex_signed_in; then
        say "  The first one is done. Setup asks you for the second one when it is time."
    else
        say "  The first one is not done yet. To do it, type: codex login"
        say "  On a computer without a screen, type: codex login --device-auth"
        say "  It shows a link and a code for the browser of your phone or another computer."
    fi
}

# The answer, and the one that does the work, a file each, for the steps
# after this one (recorded_models and recorded_harness in
# scripts/install/owner_steps.py, and deploy/models.sh). With no record
# the later steps take Claude.
record_harness() {
    local file="${EA_HARNESS_FILE:-$HOME/.local/share/ea-system/harness}"
    local models="${EA_MODELS_FILE:-$HOME/.local/share/ea-system/models}"
    if mkdir -p "$(dirname "$file")" "$(dirname "$models")" 2>/dev/null \
            && printf '%s\n' "$HARNESS" 2>/dev/null > "$file" \
            && printf '%s\n' "$MODELS" 2>/dev/null > "$models"; then
        say "  Recorded for setup: $MODELS ($models)."
    elif [ "$MODELS" = claude ]; then
        say "  Could not record the pick in $models; setup goes on with Claude."
    else
        die "could not write $file and $models, where setup reads which AI you picked. Make that folder yours, then run install.sh again."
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
        row ok curl "${v%% *}, to download programs"
    else
        row MISSING curl "downloads programs. To install it, type:"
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
            say "${RED}1 thing is missing.${RESET} Type the command under it. Then start this again:"
        else
            say "${RED}$MISSING things are missing.${RESET} Type the commands under them. Then start this again:"
        fi
        say "  $(again)"
        return 1
    fi
    say "${GREEN}Everything setup needs is here.${RESET}"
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
        out="$("$PY" -I "$SRC/scripts/install/owner_steps.py" summary --mode "$SETUP_PROFILE" --platform "$PLATFORM" --harness "$HARNESS" --models "${MODELS:-claude}" 2>/dev/null)" || out=""
    else
        out="$("$PY" -I "$SRC/scripts/install/owner_steps.py" summary --platform "$PLATFORM" --harness "$HARNESS" --models "${MODELS:-claude}" 2>/dev/null)" || out=""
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
    if uses claude; then
        install_claude
    else
        heading "Step 1 of 3: Codex, in place of Claude Code"
        say "  Codex: already installed ($CODEX_PATH). Setup needs no Claude Code."
        say "  This needs no password."
    fi
    if uses claude && uses codex; then
        say "  Codex: already installed ($CODEX_PATH)."
    fi
    record_harness
}

install_claude() {
    if [ "$HARNESS" = claude ]; then
        heading "Step 1 of 3: Claude Code, the program that runs setup"
    else
        heading "Step 1 of 3: Claude Code and Codex"
    fi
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
                HARNESS_FLAG="$2"
                shift ;;
            --harness=*) set_harness "${1#--harness=}"; HARNESS_FLAG="$HARNESS_PREF" ;;
            --models)
                [ $# -ge 2 ] || { usage >&2; exit 2; }
                set_models "$2"
                shift ;;
            --models=*) set_models "${1#--models=}" ;;
            -h|--help) usage; exit 0 ;;
            *) usage >&2; exit 2 ;;
        esac
        shift
    done
    # --models claude --harness codex asks for two different things.
    case "$MODELS_PREF" in
        claude|codex)
            [ -z "$HARNESS_FLAG" ] || [ "$HARNESS_FLAG" = "$MODELS_PREF" ] || { usage >&2; exit 2; } ;;
    esac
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
    pick_models
    if ! check_prereqs; then
        [ "$MODE" = "check" ] && owner_summary
        exit 1
    fi
    if [ "$MODE" != "check" ]; then
        ask_models
    elif [ "$ASK_MODELS" = 1 ] && [ -n "$CODEX_PATH" ]; then
        say "Claude Code and Codex are both here: install.sh asks which one does the work."
    fi
    harness_words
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
