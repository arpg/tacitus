#!/usr/bin/env bash
#
# ssh-deny-resident.sh: refuse SSH logins for the resident account (ea-bot).
# Run as root:  sudo bash deploy/ssh-deny-resident.sh [--status | --rollback]
#
# The resident owns its home, so it controls its own authorized_keys; sshd
# must therefore never accept a login for it, whatever keys that file holds.
# This writes one drop-in, /etc/ssh/sshd_config.d/01-ea-deny-resident.conf,
# with `DenyUsers <resident>`, loaded before any other drop-in. sshd -t
# validates the result before sshd is reloaded; a failed check removes the
# drop-in again. Other accounts, and SSH sessions already open, are not
# affected. Idempotent; --rollback removes the drop-in.
#
# The same on macOS, whose sshd_config includes /etc/ssh/sshd_config.d/*
# (no .conf). There launchd starts sshd for each connection, which reads the
# file then, so there is nothing to reload. A Mac whose Remote Login allows
# only some users already refuses ea-bot (the com.apple.access_ssh group);
# one that allows all users accepts a key ea-bot plants, and this drop-in
# refuses it either way. ea-bot's login shell is /usr/bin/false, which stops
# a command but not a port forward, so the shell is no substitute.
#
set -uo pipefail

RESIDENT="${EA_RESIDENT_USER:-ea-bot}"
# The paths: only a test or a root shell sets these (sudo resets the environment).
SSHD_CONFIG="${EA_SSHD_CONFIG:-/etc/ssh/sshd_config}"
DROPIN_DIR="${EA_SSHD_DROPIN_DIR:-/etc/ssh/sshd_config.d}"
DROPIN="$DROPIN_DIR/01-ea-deny-resident.conf"
DARWIN=0
[ "$(uname -s)" = Darwin ] && DARWIN=1
# sshd lives in /usr/sbin, which a Mac's sudo may leave off PATH.
PATH="$PATH:/usr/sbin:/sbin"

REAL_USER="${SUDO_USER:-}"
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
ylw(){ printf '\033[33m%s\033[0m\n' "$*"; }
fail(){ red "FAIL: $*"; exit 1; }
need_root(){ [ "$(id -u)" = 0 ] || fail "run as root:  sudo bash $0 ${1:-}"; }

dropin_text(){
  cat <<EOF
# deploy/ssh-deny-resident.sh: the resident account controls its own
# authorized_keys, so sshd never accepts a login for it.
DenyUsers $RESIDENT
EOF
}

# Linux: Include /etc/ssh/sshd_config.d/*.conf; macOS: Include /etc/ssh/sshd_config.d/*
includes_dropins(){ grep -Eq '^[[:space:]]*Include[[:space:]]+/etc/ssh/sshd_config\.d/\*(\.conf)?([[:space:]]|$)' "$SSHD_CONFIG"; }

reload_sshd(){
  # Socket-activated sshd reads its configuration per connection; a running
  # listener is reloaded, which keeps open sessions.
  local u
  if [ "$DARWIN" = 1 ]; then
    echo "  macOS: launchd starts sshd for each connection, which reads the new file then"
    return 0
  fi
  for u in ssh.service sshd.service; do
    if systemctl is-active --quiet "$u" 2>/dev/null; then
      systemctl reload "$u" || fail "systemctl reload $u"
      echo "  reloaded $u"
      return 0
    fi
  done
  echo "  no running sshd listener to reload (socket activation reads the new file per connection)"
}

privsep_dir(){
  # sshd -t and sshd -T refuse every configuration while sshd's runtime
  # directory is missing. ssh.service makes it when it starts, so where a
  # socket starts sshd (Ubuntu 24.04) it is missing until the first login.
  # Make the one sshd names, as the service does; it goes at the next boot.
  # sshd ends a line on stderr with CR LF.
  local d
  d="$(sshd -t 2>&1 | tr -d '\r' | sed -n 's/^Missing privilege separation directory: *//p' | head -1)"
  [ -n "$d" ] || return 0
  install -d -m 755 "$d" || fail "mkdir $d"
  echo "  made $d, which sshd needs to check its configuration"
}

effective(){  # the DenyUsers sshd applies to the resident, or nothing
  sshd -T -C "user=$RESIDENT,host=localhost,addr=127.0.0.1" 2>/dev/null | grep -i '^denyusers' || true
}

stage(){
  need_root
  id -u "$RESIDENT" >/dev/null 2>&1 || fail "no account '$RESIDENT'"
  command -v sshd >/dev/null || fail "sshd is not installed"
  includes_dropins || fail "$SSHD_CONFIG does not include $DROPIN_DIR/*.conf; add DenyUsers $RESIDENT there by hand"
  privsep_dir
  if [ -f "$DROPIN" ] && [ "$(cat "$DROPIN")" = "$(dropin_text)" ]; then
    echo "  $DROPIN is in place"
  else
    install -d -m 755 "$DROPIN_DIR" || fail "mkdir $DROPIN_DIR"
    dropin_text > "$DROPIN.tmp" && chmod 644 "$DROPIN.tmp" && mv -f "$DROPIN.tmp" "$DROPIN" \
      || fail "write $DROPIN"
    grn "  wrote $DROPIN"
  fi
  if ! sshd -t; then
    rm -f "$DROPIN"
    fail "sshd -t rejected the configuration; $DROPIN removed, nothing reloaded"
  fi
  reload_sshd
  local e; e="$(effective)"
  case " $e " in
    *" $RESIDENT "*|*" $RESIDENT") grn "done: sshd applies '$e' to $RESIDENT" ;;
    *) ylw "written, but sshd -T reports '${e:-no DenyUsers}' for $RESIDENT; check for an earlier DenyUsers or AllowUsers" ;;
  esac
}

status(){
  need_root --status
  privsep_dir
  if [ -f "$DROPIN" ]; then echo "drop-in: $DROPIN"; sed 's/^/  /' "$DROPIN"; else echo "drop-in: none"; fi
  echo "effective for $RESIDENT: $(effective || true)"
}

rollback(){
  need_root --rollback
  privsep_dir
  if [ -f "$DROPIN" ]; then
    rm -f "$DROPIN" || fail "rm $DROPIN"
    sshd -t || fail "sshd -t rejects the configuration without $DROPIN; fix it before reloading"
    reload_sshd
    grn "removed $DROPIN"
  else
    echo "no $DROPIN; nothing to roll back"
  fi
}

AUDIT_AFTER=""
case "${1:-}" in
  "")          AUDIT_AFTER=1; stage ;;
  --status)    status ;;
  --rollback)  AUDIT_AFTER=1; rollback ;;
  *) echo "usage: sudo bash $0 [--status | --rollback]"; exit 2 ;;
esac
[ -z "$AUDIT_AFTER" ] || audit_after_step "$CODE" "$REAL_USER"
