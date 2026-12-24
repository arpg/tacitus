#!/usr/bin/env bash
#
# deny-resident-cron.sh: ea-bot may install no crontab and no at job.
# Run as root:  sudo bash deploy/deny-resident-cron.sh [--status]
#
# Every job of the install is the owner's crontab, which runs ea-bot's work
# through sudo. A crontab or at job ea-bot installs would run a steered
# session's code on a schedule and outlive the session, so ea-bot is denied
# both: its name goes in the deny file of each, or out of an allow file
# where one exists (an allow file decides alone), and a crontab it already
# has is saved to the owner's private folder and removed.
#
# This is the macOS form of the scheduling step of deploy/harden-permissions.sh
# (its step 4b, which on Linux does the same and also switches ea-bot's
# linger off). A Mac keeps the files in /usr/lib/cron (cron.allow,
# cron.deny, at.allow, at.deny) and ships a cron.deny that does not name
# ea-bot, so cron took a crontab from it. launchd keeps no job for ea-bot,
# which has no login session (a `launchctl bootstrap`, `load` or `submit`
# from it is refused), so there is no linger to switch off. It also runs on
# Linux, with the files in /etc. deploy/apply-host.sh runs it when the daily
# boundary audit (check_resident_cron) finds the line missing on a Mac.
# Idempotent; it changes no other user's line.
set -uo pipefail

RESIDENT="${EA_RESIDENT_USER:-ea-bot}"
# Only a test or a root shell sets these (sudo resets the environment).
if [ "$(uname -s)" = Darwin ]; then
  CRON_DIR="${EA_CRON_DIR:-/usr/lib/cron}"
else
  CRON_DIR="${EA_CRON_DIR:-/etc}"
fi

REAL_USER="${SUDO_USER:-$(id -un)}"
_here="${BASH_SOURCE[0]}"; case "$_here" in */*) _here="${_here%/*}" ;; *) _here=. ;; esac
CODE="$(cd "$_here/.." && pwd)"

# The audit helper is code root runs: not from a tree the resident can write.
audit_after_step(){
  local code="$1" owner="$2" rh
  rh="$(eval echo ~ea-bot 2>/dev/null)"
  rh="$(cd "$rh" 2>/dev/null && pwd -P)"
  if [ -n "$rh" ]; then
    case "$(cd "$code" && pwd -P)/" in
      "$rh"/*) echo "[audit] run  python3 $code/scripts/boundary-audit.py  yourself, so the status light follows this step" >&2; return 0 ;;
    esac
  fi
  . "$code/deploy/audit-refresh.sh"
  audit_refresh "$owner" "$code"
}

red(){ printf '\033[31m%s\033[0m\n' "$*"; }
grn(){ printf '\033[32m%s\033[0m\n' "$*"; }
fail(){ red "FAIL: $*"; exit 1; }
need_root(){ [ "$(id -u)" = 0 ] || fail "run as root:  sudo bash $0 ${1:-}"; }

# 0 when $1 names the resident on a line of its own.
names_resident(){ [ -f "$1" ] && grep -qx "$RESIDENT" "$1"; }

# The kinds this host schedules: cron always, at when its command exists.
kinds(){ echo cron; command -v at >/dev/null 2>&1 && echo at; return 0; }

# 0 when the resident may install a job of kind $1.
allowed(){
  local allow="$CRON_DIR/$1.allow" deny="$CRON_DIR/$1.deny"
  if [ -f "$allow" ]; then names_resident "$allow"; return; fi
  ! names_resident "$deny"
}

owner_private(){
  local owner="${SUDO_USER:-}" home=""
  [ -n "$owner" ] && [ "$owner" != root ] || return 1
  if command -v dscl >/dev/null 2>&1; then
    home="$(dscl . -read "/Users/$owner" NFSHomeDirectory 2>/dev/null | awk '{print $2; exit}')"
  fi
  [ -n "$home" ] || home="$(getent passwd "$owner" 2>/dev/null | cut -d: -f6)"
  [ -n "$home" ] && [ -d "$home/.ea-private" ] && [ ! -L "$home/.ea-private" ] || return 1
  echo "$home/.ea-private"
}

stage(){
  need_root
  id -u "$RESIDENT" >/dev/null 2>&1 || fail "no account '$RESIDENT'"
  local jobs saved priv kind allow deny tmp
  jobs="$(crontab -l -u "$RESIDENT" 2>/dev/null || true)"
  if [ -n "$(printf '%s\n' "$jobs" | grep -vE '^[[:space:]]*(#|$)' || true)" ]; then
    if priv="$(owner_private)"; then
      saved="$priv/$RESIDENT-crontab.removed.$(date +%Y%m%d%H%M%S)"
      ( umask 077 && printf '%s\n' "$jobs" > "$saved" ) || fail "could not save the crontab to $saved"
      chown "$SUDO_USER" "$saved"
      echo "  a copy of $RESIDENT's crontab is in $saved"
    else
      echo "  $RESIDENT's crontab (not saved: no owner-private folder):"
      printf '%s\n' "$jobs" | sed 's/^/    /'
    fi
    crontab -r -u "$RESIDENT" || fail "could not remove $RESIDENT's crontab"
    echo "  removed $RESIDENT's crontab (nothing in the install writes one)"
  fi
  for kind in $(kinds); do
    allow="$CRON_DIR/$kind.allow"; deny="$CRON_DIR/$kind.deny"
    if [ -f "$allow" ]; then
      if names_resident "$allow"; then
        # In place, so the file keeps its owner and mode; the same on BSD and GNU.
        tmp="$(grep -vx "$RESIDENT" "$allow" || true)"
        printf '%s\n' "$tmp" | sed '/^$/d' > "$allow" || fail "could not rewrite $allow"
        echo "  $allow no longer lists $RESIDENT"
      else
        echo "  $allow exists and does not list $RESIDENT"
      fi
    elif names_resident "$deny"; then
      echo "  $deny already lists $RESIDENT"
    else
      [ -e "$deny" ] || { : > "$deny" && chmod 644 "$deny"; } || fail "could not create $deny"
      # A file that does not end in a newline would join the name to its last line.
      [ ! -s "$deny" ] || [ -z "$(tail -c 1 "$deny")" ] || echo >> "$deny"
      echo "$RESIDENT" >> "$deny" || fail "could not write $deny"
      echo "  $deny lists $RESIDENT"
    fi
  done
  for kind in $(kinds); do
    allowed "$kind" && fail "$RESIDENT may still install $kind jobs (see $CRON_DIR/$kind.allow and $kind.deny)"
  done
  grn "done: $RESIDENT may install no $(kinds | paste -sd/ -) job"
}

status(){
  local kind
  for kind in $(kinds); do
    if allowed "$kind"; then echo "$kind: $RESIDENT may install jobs"; else echo "$kind: $RESIDENT is denied"; fi
  done
  if [ "$(id -u)" = 0 ]; then
    if crontab -l -u "$RESIDENT" >/dev/null 2>&1; then echo "crontab: $RESIDENT has one"; else echo "crontab: none"; fi
  fi
}

AUDIT_AFTER=""
case "${1:-}" in
  "")        AUDIT_AFTER=1; stage ;;
  --status)  status ;;
  *) echo "usage: sudo bash $0 [--status]"; exit 2 ;;
esac
[ -z "$AUDIT_AFTER" ] || audit_after_step "$CODE" "$REAL_USER"
