#!/usr/bin/env bash
# models.sh: which AI the assistant works with, as the person said it to
# install.sh. Each step of setup that would ask for a Claude login, or for
# a Codex one, sources this file, so all of them follow the one answer.
#
#   models_picked <your home>        claude, codex or "claude codex"; empty
#                                    when nothing usable is recorded, which
#                                    every step takes as Claude
#   models_want_claude <your home>   0 when Claude is one of them
#   models_want_codex <your home>    0 when Codex is one of them
#   models_worker <your home>        claude or codex: the one that does the
#                                    work, empty when it is not recorded
#   models_add <your home> <model>   writes one more model into the answer,
#                                    run as you, never as root
#   models_set_worker <your home> <model>
#                                    writes which one does the work, run as
#                                    you, never as root
#   models_now <command>             the command runs model_routing.py, as you:
#                                    Claude or Codex: the one that does the
#                                    work at this moment, empty when the
#                                    routing table gave no answer
#   install_claude_for_bot <its home>
#                                    ea-bot's own Claude Code
#   CLAUDE_LOGIN_LOOK, CODEX_LOGIN_LOOK
#                                    for sh -c as ea-bot, its home as $1:
#                                    "yes" or "no", whether it has a sign-in
#                                    of that kind; a look that did not run
#                                    says neither
#
# The answer is what the person wants. What is set up is another record, in
# your private folder (preprocessor/model_routing.py set-up).
#
# Run on its own, as you, it adds one model to the answer:
#   bash deploy/models.sh add claude

models_file(){ printf '%s\n' "${EA_MODELS_FILE:-$1/.local/share/ea-system/models}"; }
models_picked(){
  local f w=""
  f="$(models_file "$1")"
  [ ! -f "$f" ] || w="$(head -c 64 "$f" 2>/dev/null | tr -s '[:space:]' ' ')" || w=""
  w="${w# }"
  case "${w% }" in claude|codex|"claude codex") printf '%s\n' "${w% }" ;; esac
}
models_want_claude(){ [ "$(models_picked "$1")" != codex ]; }
models_want_codex(){ case "$(models_picked "$1")" in *codex) return 0 ;; *) return 1 ;; esac; }
models_worker(){
  local w=""
  w="$(head -c 64 "${EA_HARNESS_FILE:-$1/.local/share/ea-system/harness}" 2>/dev/null | tr -d '[:space:]')" || w=""
  case "$w" in claude|codex) printf '%s\n' "$w" ;; esac
}
models_add(){
  local f
  f="$(models_file "$1")"
  case "$2:$(models_picked "$1")" in
    claude:codex|codex:claude|codex:) ;;
    claude:*|codex:*) return 0 ;;
    *) return 2 ;;
  esac
  mkdir -p "$(dirname "$f")" && printf 'claude codex\n' > "$f.new" && mv -f "$f.new" "$f"
}
models_set_worker(){
  local f="${EA_HARNESS_FILE:-$1/.local/share/ea-system/harness}"
  mkdir -p "$(dirname "$f")" && printf '%s\n' "$2" > "$f.new" && mv -f "$f.new" "$f"
}
models_now(){
  local w=""
  w="$("$@" show --json 2>/dev/null | python3 -c 'import json, sys; print(json.load(sys.stdin)["hosted_default"])' 2>/dev/null)" || w=""
  case "$w" in claude) echo Claude ;; codex) echo Codex ;; esac
}

# From /: ea-bot cannot enter the folder you are in, and the installer stops
# without one. Its program updates itself; nothing is copied from yours.
install_claude_for_bot(){
  ( cd / && sudo -u "${EA_BOT_USER:-ea-bot}" env HOME="$1" bash -c 'cd "$HOME" && curl -fsSL https://claude.ai/install.sh -o "$HOME/.claude-install.sh" && bash "$HOME/.claude-install.sh"; rc=$?; rm -f "$HOME/.claude-install.sh"; exit $rc' )
}
# For Claude a browser login's file, or the year-long token in its settings.
CLAUDE_LOGIN_LOOK='if test -s "$1/.claude/.credentials.json" \
  || grep -q "\"CLAUDE_CODE_OAUTH_TOKEN\": *\"[^\"]" "$1/.claude/settings.json" 2>/dev/null; then echo yes; else echo no; fi'
CODEX_LOGIN_LOOK='if test -s "$1/.codex/auth.json"; then echo yes; else echo no; fi'

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  if [ "$#" != 2 ] || [ "$1" != add ]; then echo "usage: bash $0 add claude|codex" >&2; exit 2; fi
  [ "$(id -u)" != 0 ] || { echo "run it as yourself, not as root" >&2; exit 2; }
  models_add "$HOME" "$2" || { echo "your answer was not written: $(models_file "$HOME")" >&2; exit 1; }
fi
