#!/bin/bash
# resident-netpolicy-load.sh: keeps the resident's network policy in pf, and
# says whether it is in effect.
#
# macOS only. deploy/enable-resident-netpolicy.sh installs it root-owned as
# /usr/local/libexec/ea-resident-netpolicy-load.sh, and the LaunchDaemon
# org.ea-system.ea-resident-netpolicy runs it as root at boot, every minute
# and when the resolver's file changes:
#
#     ea-resident-netpolicy-load.sh RULES ANCHOR TOKEN_FILE STATE_FILE
#
# Each run:
#   1. holds a pf enable reference of its own (pfctl -E, its token kept in
#      TOKEN_FILE), and takes a new one when that one is gone: after a
#      boot, or after another program's `pfctl -d`, which turns pf off and
#      drops every reference.
#   2. loads RULES into ANCHOR when the file changed or the anchor is empty
#      (one step; nothing else in pf changes), then refills the anchor's
#      tables ea_self (this Mac's addresses) and ea_onlink (the networks of
#      its interfaces) from the live interfaces, so an address or a network
#      this Mac joined since is refused from this run on.
#   3. checks that the policy is in effect, not only loaded: pf enabled, the
#      main ruleset still evaluating anchor "com.apple/*", lo0 not skipped,
#      no anchor before ours with a pass quick rule that can match an
#      outgoing packet, and, at most every five minutes, a connect as ea-bot
#      to a listener of its own on 127.0.0.1 that must not get through.
#   4. denies ea-bot direct access to the Tailscale daemons' local API, as
#      defence in depth (it lifts no rule of the web chat's): a deny entry
#      on the standalone app's folder, which files made there later inherit,
#      so a new token file is born denied, and on each token file there now;
#      a deny entry (write, which a connect needs) on the open-source
#      daemon's socket, put back whenever the daemon makes a new one, since
#      it lives in a shared folder no deny may cover (between the socket's
#      making and this run there is a window). Then, as a best effort, it
#      looks for a connection of ea-bot's to a daemon socket left from
#      before the deny, and, when an endpoint is new or at most every five
#      minutes, checks that a read of each token, a connect to each socket
#      and a connect to the standalone app's loopback port fail as ea-bot.
#      api_direct=denied names the endpoints it judged by inode
#      (api_direct_judged); the audit and the doctor read it
#      (botcore/botcore/chat/tailnet_source.py,
#      resident_direct_access_denied_mac).
#   5. writes what it found to STATE_FILE (key=value lines, root's, readable
#      by all), which the doctor, the status light, the web chat and the
#      boundary audit read, and logs one line when pf refused ea-bot's
#      packets since the last run (at most one a minute).
#   6. fails closed: when RULES is missing, is not root's alone, or pf
#      refuses it, it loads the fallback below instead (this Mac and every
#      local range refused to the resident, with no allowlist) and exits 1.
#      It exits 1 too when the policy is loaded but not in effect.
#
# With no ea-bot account it loads nothing and exits 0. Its output goes to
# the LaunchDaemon's log, /var/log/ea-resident-netpolicy.log.
set -u
# launchd gives the job its default PATH, and sudo its secure path; with none, the system's.
export PATH="${PATH:-/usr/bin:/bin:/usr/sbin:/sbin}"
RULES="${1:-/etc/ea/resident-netpolicy.pf}"
ANCHOR="${2:-com.apple/250.ea-resident}"
TOKEN_FILE="${3:-/var/run/ea-resident-netpolicy.token}"
STATE_FILE="${4:-/var/run/ea-resident-netpolicy.state}"
RESIDENT=ea-bot
PROBE_EVERY=300
# The local ranges of preprocessor/resident_netpolicy.py (DENY4, DENY6);
# tests/test_resident_netpolicy_macos.py keeps the two the same.
LOCAL4="0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 192.168.0.0/16 224.0.0.0/4 240.0.0.0/4"
LOCAL6="::/127 64:ff9b:1::/48 fc00::/7 fe80::/10 fec0::/10 ff00::/8"

say(){ echo "$(date '+%Y-%m-%dT%H:%M:%S') ea-resident-netpolicy: $*"; }
# pfctl names the missing ALTQ on every call, and warns about -f on a load
quiet(){ grep -v -e 'ALTQ' -e 'Use of -f option' -e 'present in the main ruleset' -e 'See /etc/pf.conf' -e '^$' || true; }
prev(){ [ -f "$STATE_FILE" ] && sed -n "s/^$1=//p" "$STATE_FILE" | head -1; }

uid="$(id -u "$RESIDENT" 2>/dev/null)" || { say "no $RESIDENT account: nothing to load"; exit 0; }
now="$(date +%s)"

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
    "block return out quick on lo0 inet6 proto { tcp udp } from any to fe80::/10" \
    "block return out quick proto { tcp udp } from any to { $to } user $uid" \
    | pfctl -a "$ANCHOR" -f - 2>&1 | quiet
}

# This Mac's addresses ("self A") and its interfaces' networks ("net A/L"),
# from ifconfig; a table takes an address with its prefix and keeps the
# network. Link-local addresses (with a scope) are the lo0 rule's.
live(){
  ifconfig -a 2>/dev/null | awk '
    function bits(h,   n, i, c) { h = tolower(h); sub(/^0x/, "", h); n = 0
      for (i = 1; i <= length(h); i++) { c = substr(h, i, 1)
        n += (c == "f") ? 4 : (c == "e") ? 3 : (c == "c") ? 2 : (c == "8") ? 1 : 0 }
      return n }
    /^[A-Za-z0-9_.-]+: flags=/ { up = ($0 ~ /<UP[,>]/); lo = ($0 ~ /LOOPBACK/); next }
    $1 == "inet" { m = ""; for (i = 3; i < NF; i++) if ($i == "netmask") m = $(i + 1)
      print "self " $2; if (up && !lo && m != "" && bits(m) < 32) print "net " $2 "/" bits(m) }
    $1 == "inet6" && $2 !~ /%/ { p = ""; for (i = 3; i < NF; i++) if ($i == "prefixlen") p = $(i + 1)
      print "self " $2; if (up && !lo && p != "" && p + 0 < 128) print "net " $2 "/" p }'
}

refill(){   # $1 table, then the addresses
  local table="$1"; shift
  pfctl -a "$ANCHOR" -t "$table" -T replace "$@" >/dev/null 2>&1
}

# What keeps the loaded rules from holding, one reason a line; none: in effect.
not_in_effect(){
  local a
  pfctl -s info 2>/dev/null | grep -q '^Status: Enabled' || echo "pf is disabled"
  pfctl -sr 2>/dev/null | grep -q '^anchor "com.apple/\*"' \
    || echo "the main ruleset no longer evaluates anchor \"com.apple/*\" (a pf.conf reload without it)"
  pfctl -s Interfaces -v 2>/dev/null | grep -q '^lo0 (skip)' && echo "pf skips lo0 (set skip on lo0)"
  pfctl -a "$ANCHOR" -sr 2>/dev/null | grep -q "user = $uid" || echo "the anchor $ANCHOR has no rules"
  for a in $(pfctl -a com.apple -s Anchors -v 2>/dev/null); do
    [ "$a" = "$ANCHOR" ] && continue
    if [ "$(printf '%s\n%s\n' "$a" "$ANCHOR" | LC_ALL=C sort | head -1)" = "$a" ] \
       && pfctl -a "$a" -sr 2>/dev/null | grep -E '^pass( out)? ' | grep -v ' in ' | grep -q ' quick'; then
      echo "the anchor $a, evaluated before ours, has a pass quick rule"
    fi
  done
  pfctl -sr 2>/dev/null | awk '/^anchor "com.apple\/\*"/ {exit} /^pass/ && / quick/ && !/ in / {print; exit}' \
    | grep -q . && echo "the main ruleset passes outgoing packets quick before anchor \"com.apple/*\""
}

# A connect as ea-bot to a listener of this run on 127.0.0.1: 0 when it got
# through.
reached(){
  local port=$(( 47800 + now % 100 )) np ok=1
  nc -l 127.0.0.1 "$port" >/dev/null 2>&1 & np=$!
  sleep 0.3
  if kill -0 "$np" 2>/dev/null; then
    ( cd / && sudo -n -u "$RESIDENT" /usr/bin/nc -z -G 2 127.0.0.1 "$port" ) >/dev/null 2>&1 && ok=0
    kill "$np" 2>/dev/null
  else
    ok=2   # no listener: no answer either way
  fi
  wait "$np" 2>/dev/null
  return "$ok"
}

refused_packets(){
  pfctl -a "$ANCHOR" -sr -v 2>/dev/null | awk '
    /^block/ && /user =/ { b = 1; next }
    /^[a-z]/ { b = 0 }
    b && /Packets:/ { for (i = 1; i <= NF; i++) if ($i == "Packets:") n += $(i + 1); b = 0 }
    END { print n + 0 }'
}

# The Tailscale daemons' local API endpoints (tailnet_source.mac_endpoints):
# the standalone app's token files, the open-source daemon's sockets.
# (launchd sets neither variable; a test does)
TS_DIR="${EA_TS_DIR:-/Library/Tailscale}"
TS_SOCKETS="${EA_TS_SOCKETS:-/var/run/tailscaled.socket}"
endpoints(){   # "token PATH" and "socket PATH" lines
  local f
  for f in "$TS_DIR"/sameuserproof-*; do
    case "${f##*/sameuserproof-}" in ''|*[!0-9]*) continue ;; esac
    [ -f "$f" ] && [ ! -L "$f" ] && echo "token $f"
  done
  for f in $TS_SOCKETS; do
    [ -S "$f" ] && [ ! -L "$f" ] && echo "socket $f"
  done
  return 0
}
# The deny on the standalone app's folder: no listing, no way through, and
# the same for every file and folder made there later.
DIR_RIGHTS="list,search,readattr,readextattr,readsecurity,file_inherit,directory_inherit"
# 0 when PATH carries the deny entry for ea-bot naming exactly RIGHTS.
has_deny(){ ls -led "$1" 2>/dev/null | grep -q "^ *[0-9]*: user:$RESIDENT deny $2\$"; }
# 0 when, as far as lsof shows, a socket of ea-bot's is connected to one
# the daemon accepted on PATH (ea-bot's end named by its peer's address,
# the daemon's by its own address and the path). A best effort: a
# connection made in the window and handed to another process, or closed
# and made again between two runs, is not seen.
left_over_best_effort(){
  local mine theirs a
  mine="$(lsof -a -u "$RESIDENT" -U -F n 2>/dev/null | sed -n 's/^n->//p')"
  [ -n "$mine" ] || return 1
  theirs="$(lsof -U -F dn 2>/dev/null | awk -v p="$1" '/^d/ {d = substr($0, 2)} /^n/ && substr($0, 2) == p {print d}')"
  for a in $mine; do
    printf '%s\n' "$theirs" | grep -qx "$a" && return 0
  done
  return 1
}
# As ea-bot: 0 when the endpoint KIND PATH answered (a token read, a
# socket connect, where curl exits 7 when the connect is refused, or a
# connect to a loopback port).
as_resident_reaches(){
  local rc
  case "$1" in
    token) ( cd / && sudo -n -u "$RESIDENT" /bin/cat "$2" ) >/dev/null 2>&1 ;;
    socket) ( cd / && sudo -n -u "$RESIDENT" /usr/bin/curl -s -m 3 -o /dev/null \
                --unix-socket "$2" http://local-tailscaled.sock/localapi/v0/status ) >/dev/null 2>&1
            rc=$?; [ "$rc" != 7 ] ;;
    port) ( cd / && sudo -n -u "$RESIDENT" /usr/bin/nc -z -G 2 127.0.0.1 "$2" ) >/dev/null 2>&1 ;;
  esac
}
# Prints the reasons ea-bot's direct access is not denied, one a line; sets
# api_judged (the endpoints judged closed, "PATH@INODE ...") and api_any.
local_api(){
  local kind path ino rights port probe_due=0 list
  api_judged=""; api_any=0
  if [ -d "$TS_DIR" ] && [ ! -L "$TS_DIR" ]; then
    api_any=1
    if ! has_deny "$TS_DIR" "$DIR_RIGHTS"; then
      chmod +a "user:$RESIDENT deny $DIR_RIGHTS" "$TS_DIR" 2>/dev/null
      if has_deny "$TS_DIR" "$DIR_RIGHTS"; then
        say "direct API access: put the deny entry for $RESIDENT on $TS_DIR" >&2
      else
        echo "no deny entry for $RESIDENT on $TS_DIR"
      fi
    fi
  fi
  list="$(endpoints)"
  [ -n "$list" ] || return 0
  api_any=1
  [ $(( now - ${api_probed:-0} )) -ge "$PROBE_EVERY" ] && probe_due=1
  while read -r kind path; do
    ino="$(stat -f %i "$path" 2>/dev/null)"
    case " $(prev api_direct_judged) " in *" $path@$ino "*) ;; *) probe_due=1 ;; esac
  done <<EOF_ENDPOINTS
$list
EOF_ENDPOINTS
  [ "$probe_due" = 1 ] && api_probed="$now"
  while read -r kind path; do
    rights=read; [ "$kind" = socket ] && rights=write,append
    if ! has_deny "$path" "$rights"; then
      chmod +a "user:$RESIDENT deny $rights" "$path" 2>/dev/null
      if ! has_deny "$path" "$rights"; then
        echo "no deny entry for $RESIDENT on $path"; continue
      fi
      say "direct API access: put the deny entry for $RESIDENT on $path" >&2
    fi
    if [ "$kind" = socket ] && left_over_best_effort "$path"; then
      echo "$RESIDENT holds a connection to $path from before its deny entry (seen by lsof)"; continue
    fi
    if [ "$probe_due" = 1 ] && as_resident_reaches "$kind" "$path"; then
      echo "a $([ "$kind" = token ] && echo read || echo connect) of $path as $RESIDENT got through"
      continue
    fi
    api_judged="$api_judged $path@$(stat -f %i "$path" 2>/dev/null)"
  done <<EOF_ENDPOINTS
$list
EOF_ENDPOINTS
  port="$(readlink "$TS_DIR/ipnport" 2>/dev/null)"
  case "$port" in
    ''|*[!0-9]*) ;;
    *) if [ "$probe_due" = 1 ] && as_resident_reaches port "$port"; then
         echo "a connect as $RESIDENT to the standalone app's local API port 127.0.0.1:$port got through"
       fi ;;
  esac
  return 0
}

write_state(){   # key=value lines on stdin
  local tmp="$STATE_FILE.tmp"
  cat > "$tmp" && chmod 644 "$tmp" && mv -f "$tmp" "$STATE_FILE"
}

status=0
mode=rules
hold_pf || status=1
loaded="$(prev loaded)"
reloaded=0
if ! trusted; then
  say "$RULES is missing or not root's alone: loaded the fallback (every local range refused, no allowlist)"
  fallback
  mode=fallback
  status=1
else
  sum="$(cksum < "$RULES" | awk '{print $1}')"
  if [ "$sum" != "$(prev rules_sum)" ] || ! pfctl -a "$ANCHOR" -sr 2>/dev/null | grep -q .; then
    if out="$(pfctl -a "$ANCHOR" -f "$RULES" 2>&1)"; then
      loaded="$now"; reloaded=1
    else
      say "pf refused $RULES: $(printf '%s' "$out" | quiet | tail -3 | tr '\n' ' ')"
      say "loaded the fallback (every local range refused, no allowlist)"
      fallback
      mode=fallback
      status=1
      sum=""
    fi
  fi
fi
if [ "$mode" = rules ]; then
  addrs="$(live)"
  refill ea_self 127.0.0.1 ::1 $(printf '%s\n' "$addrs" | awk '$1 == "self" {print $2}' | sort -u)
  refill ea_onlink $(printf '%s\n' "$addrs" | awk '$1 == "net" {print $2}' | sort -u)
fi

why="$(not_in_effect)"
probe="$(prev probe)"; probed="$(prev probed)"
if [ -z "$why" ] && [ $(( now - ${probed:-0} )) -ge "$PROBE_EVERY" -o "$reloaded" = 1 -o "$probe" != refused ]; then
  reached; rc=$?
  probed="$now"
  case "$rc" in
    0) probe=reached; why="a connect as $RESIDENT to a listener on 127.0.0.1 got through" ;;
    1) probe=refused ;;
    *) probe=skipped ;;
  esac
elif [ -n "$why" ]; then
  probe=skipped
fi
if [ -n "$why" ]; then
  printf '%s\n' "$why" | while IFS= read -r line; do say "NOT IN EFFECT: $line"; done
  status=1
fi

api_probed="$(prev api_direct_probed)"
api_out="$(mktemp "${TMPDIR:-/tmp}/ea-localapi.XXXXXX")"
local_api > "$api_out"
api_why="$(cat "$api_out")"; rm -f "$api_out"
api_judged="${api_judged# }"
if [ "$api_any" != 1 ]; then
  api=none
elif [ -z "$api_why" ] && [ -z "$why" ] && [ "$mode" = rules ]; then
  api=denied
else
  api=open
  [ -n "$api_why" ] && printf '%s\n' "$api_why" | while IFS= read -r line; do say "DIRECT API ACCESS OPEN: $line"; done
  [ -z "$api_why" ] && say "DIRECT API ACCESS OPEN: the network policy is not in effect"
fi

refused="$(refused_packets)"
before="$(prev refused)"
if [ "$reloaded" = 1 ]; then before=0; fi
if [ "${refused:-0}" -gt "${before:-0}" ]; then
  say "pf refused $(( refused - ${before:-0} )) packet(s) of $RESIDENT since the last run ($refused since the rules loaded)"
fi

{
  echo "time=$now"
  echo "in_effect=$([ -z "$why" ] && [ "$mode" = rules ] && echo 1 || echo 0)"
  echo "mode=$mode"
  echo "why=$(printf '%s' "$why" | tr '\n' ';' | sed 's/;$//')"
  echo "refused=${refused:-0}"
  echo "loaded=${loaded:-}"
  echo "rules_sum=${sum:-}"
  echo "probe=${probe:-skipped}"
  echo "probed=${probed:-}"
  echo "api_direct=$api"
  echo "api_direct_why=$(printf '%s' "$api_why" | tr '\n' ';' | sed 's/;$//')"
  echo "api_direct_judged=$api_judged"
  echo "api_direct_probed=${api_probed:-}"
} | write_state
exit "$status"
