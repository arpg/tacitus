#!/bin/bash
# resident-netpolicy-load.sh: loads the resident's network policy into pf.
#
# macOS only. deploy/enable-resident-netpolicy.sh installs it root-owned as
# /usr/local/libexec/ea-resident-netpolicy-load.sh, and the LaunchDaemon
# org.ea-system.ea-resident-netpolicy runs it as root at boot and every five
# minutes:
#
#     ea-resident-netpolicy-load.sh RULES ANCHOR TOKEN_FILE
#
# Each run:
#   1. holds a pf enable reference of its own (pfctl -E, its token kept in
#      TOKEN_FILE), and takes a new one when that one is gone: after a
#      boot, or after another program's `pfctl -d`, which turns pf off and
#      drops every reference. So pf is on again within five minutes.
#   2. loads RULES into ANCHOR, which /etc/pf.conf's anchor "com.apple/*"
#      evaluates: the anchor's rules are replaced in one step and nothing
#      else in pf changes. pf reads `self` (this host's addresses) at each
#      load, so an address gained since is refused from the next run.
#   3. fails closed: when RULES is missing, is not root's alone, or pf
#      refuses it, it loads the fallback below instead (this host and every
#      local range refused to the resident, with no allowlist, so its own
#      deck servers and the tool gateway refuse it too) and exits 1, which
#      `launchctl print`, the boundary audit and the doctor show.
#
# With no ea-bot account it loads nothing and exits 0. Its output goes to
# the LaunchDaemon's log, /var/log/ea-resident-netpolicy.log.
set -u
# launchd gives the job its default PATH, and sudo its secure path; with none, the system's.
export PATH="${PATH:-/usr/bin:/bin:/usr/sbin:/sbin}"
RULES="${1:-/etc/ea/resident-netpolicy.pf}"
ANCHOR="${2:-com.apple/250.ea-resident}"
TOKEN_FILE="${3:-/var/run/ea-resident-netpolicy.token}"
RESIDENT=ea-bot
# The local ranges of preprocessor/resident_netpolicy.py (DENY4, DENY6);
# tests/test_resident_netpolicy_macos.py keeps the two the same.
LOCAL4="0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 192.168.0.0/16 224.0.0.0/4 240.0.0.0/4"
LOCAL6="::/127 64:ff9b:1::/48 fc00::/7 fe80::/10 fec0::/10 ff00::/8"

say(){ echo "$(date '+%Y-%m-%dT%H:%M:%S') ea-resident-netpolicy: $*"; }
# pfctl names the missing ALTQ on every call, and warns about -f on a load
quiet(){ grep -v -e 'ALTQ' -e 'Use of -f option' -e 'present in the main ruleset' -e 'See /etc/pf.conf' -e '^$' || true; }

uid="$(id -u "$RESIDENT" 2>/dev/null)" || { say "no $RESIDENT account: nothing to load"; exit 0; }

hold_pf(){
  local token
  token="$(cat "$TOKEN_FILE" 2>/dev/null || true)"
  if [ -n "$token" ] && pfctl -s References 2>/dev/null | awk '{print $3}' | grep -qx "$token"; then
    return 0
  fi
  token="$(pfctl -E 2>&1 | awk '/^Token/ {print $NF}')"
  if [ -z "$token" ]; then
    say "pfctl -E gave no token: pf may be off"
    return 1
  fi
  ( umask 077 && printf '%s\n' "$token" > "$TOKEN_FILE" )
  say "pf enabled (reference $token)"
}

trusted(){
  [ -f "$RULES" ] && [ ! -L "$RULES" ] \
    && [ -n "$(find "$RULES" -maxdepth 0 -user 0 ! -perm -g+w ! -perm -o+w 2>/dev/null)" ]
}

fallback(){
  local to
  to="$(echo self $LOCAL4 $LOCAL6 | sed 's/ /, /g')"
  printf '%s\n' \
    "# the fallback of ea-resident-netpolicy-load.sh: every local range refused, no allowlist" \
    "block return out quick proto tcp from any to { $to } user $uid" \
    "block drop out quick proto udp from any to { $to } user $uid" \
    | pfctl -a "$ANCHOR" -f - 2>&1 | quiet
}

status=0
hold_pf || status=1
if ! trusted; then
  say "$RULES is missing or not root's alone: loaded the fallback (every local range refused, no allowlist)"
  fallback
  exit 1
fi
if ! out="$(pfctl -a "$ANCHOR" -f "$RULES" 2>&1)"; then
  say "pf refused $RULES: $(printf '%s' "$out" | quiet | tail -3 | tr '\n' ' ')"
  say "loaded the fallback (every local range refused, no allowlist)"
  fallback
  exit 1
fi
exit "$status"
