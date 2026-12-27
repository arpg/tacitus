#!/bin/bash
#
# resident-netpolicy.sh: the resident's network policy on macOS, as pf rules.
# deploy/enable-resident-netpolicy.sh runs it on a Mac, with the same
# arguments, so the command is the same on both systems:
#
#     sudo bash deploy/enable-resident-netpolicy.sh             # install or refresh
#     sudo bash deploy/enable-resident-netpolicy.sh --status    # job, pf, anchor counters, drift, probes
#     sudo bash deploy/enable-resident-netpolicy.sh --rollback  # remove it all
#     bash deploy/enable-resident-netpolicy.sh --print [--facts FILE]
#                                                  # the rules it would load; no root, changes nothing
#
# The Linux policy is an nftables table matched on ea-bot's uid. Here the
# same facts and allowlist (preprocessor/resident_netpolicy.py render_pf)
# become pf rules matched on ea-bot's uid (`user <uid>`), in the anchor
# com.apple/250.ea-resident. The stock /etc/pf.conf evaluates every anchor
# under com.apple, so no system file is edited and no other user's traffic
# changes. A TCP or UDP connect to this host or a local network is refused
# (pf answers at once, except on lo0, where a connect to this host runs to
# its timeout), and the internet stays open.
#
# Persistent: the rules file /etc/ea/resident-netpolicy.pf, the root-owned
# loader /usr/local/libexec/ea-resident-netpolicy-load.sh and the
# LaunchDaemon org.ea-system.ea-resident-netpolicy, which runs the loader at
# boot, every minute and when the resolver's file changes. The loader keeps
# a pf enable reference of its own (pf is on again at its next run after
# another program's `pfctl -d`), refills this Mac's addresses and networks
# from the live interfaces, checks the policy is in effect and writes what
# it found to /var/run/ea-resident-netpolicy.state, and fails closed: a
# rules file that is missing, not root's alone, or refused by pf gives way
# to a fallback that refuses every local range with no allowlist. Either
# way the job's exit status says so. The loader also denies ea-bot direct
# access to the Tailscale daemons' local API (a deny entry on the standalone
# app's folder, which new files there inherit, and on the open-source
# daemon's socket, put back on each new one), as defence in depth, and
# records whether that holds for the audit and the doctor. --rollback
# removes those entries too.
#
# Bash 3.2 (the one macOS ships). Root runs the renderer from this
# checkout, so the checkout must not be one the resident can replace.
set -euo pipefail

RESIDENT=ea-bot
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
POLICY_PY="$REPO_DIR/preprocessor/resident_netpolicy.py"
LOADER_SRC="$REPO_DIR/deploy/macos/resident-netpolicy-load.sh"
# The places, which only a test moves (sudo resets the environment).
RULES_DIR="${EA_NETPOLICY_ETC:-/etc/ea}"
RULES="$RULES_DIR/resident-netpolicy.pf"
LIBEXEC="${EA_LIBEXEC_DIR:-/usr/local/libexec}"
LOADER="$LIBEXEC/ea-resident-netpolicy-load.sh"
LAUNCHD="${EA_LAUNCHD_DIR:-/Library/LaunchDaemons}"
TOKEN="${EA_NETPOLICY_RUN:-/var/run}/ea-resident-netpolicy.token"
STATE="${EA_NETPOLICY_RUN:-/var/run}/ea-resident-netpolicy.state"
LOG=/var/log/ea-resident-netpolicy.log
ANCHOR=com.apple/250.ea-resident
INTERVAL=60
# A job no install had before the label rename, so it has the neutral
# prefix on every Mac (preprocessor/launchd_labels.py NEUTRAL_PREFIX).
LABEL=org.ea-system.ea-resident-netpolicy
PLIST="$LAUNCHD/$LABEL.plist"
TMP=""
trap '[ -z "$TMP" ] || rm -f -- "$TMP"' EXIT

say(){ echo "[netpolicy] $*"; }
die(){ echo "[netpolicy] $*" >&2; exit 1; }
need_root(){
    [ "$(id -u)" -eq 0 ] || die "run as root: sudo bash deploy/enable-resident-netpolicy.sh ${1:-}"
}
# pfctl names the missing ALTQ on every call, and warns about -f on a load
quiet(){ grep -v -e 'ALTQ' -e 'Use of -f option' -e 'present in the main ruleset' -e 'See /etc/pf.conf' -e '^$' || true; }

# Root runs the renderer with the system's Python, as the Linux script runs
# /usr/bin/python3: a root-owned interpreter the owner cannot replace, never
# the owner's own (Homebrew's, the install's), which the owner can write.
# The renderer needs only the standard library (resident_netpolicy.py reads
# the deck and gateway ports from their modules' source); on a Mac the
# system's python3 comes with the Command Line Tools, which git needs.
# EA_NETPOLICY_PY: only a test names it (sudo resets the environment).
PY="${EA_NETPOLICY_PY:-/usr/bin/python3}"
policy(){
    "$PY" -I -c 'import sys' 2>/dev/null \
        || die "the system's python3 ($PY) does not run: xcode-select --install, then run this again"
    "$PY" -I "$POLICY_PY" "$@"
}

trusted_repo(){
    local home
    [ -f "$POLICY_PY" ] || die "missing $POLICY_PY"
    home="$(dscl . -read "/Users/$RESIDENT" NFSHomeDirectory 2>/dev/null | awk '{print $2}')"
    [ -n "$home" ] || die "the $RESIDENT user does not exist (run scripts/install/setup-ea-user-macos.sh first)"
    case "$(cd "$REPO_DIR" && pwd -P)/" in
        "$(cd "$home" 2>/dev/null && pwd -P || echo "$home")"/*)
            die "refusing to run code from $REPO_DIR, which is in the resident's home;" \
                "run the script from the owner's checkout or /opt/ea-system" ;;
    esac
}

write_plist(){
    cat > "$PLIST.tmp" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- Written by deploy/enable-resident-netpolicy.sh. Do not edit; re-run it. -->
<plist version="1.0">
<dict>
    <key>Label</key><string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>$LOADER</string>
        <string>$RULES</string>
        <string>$ANCHOR</string>
        <string>$TOKEN</string>
        <string>$STATE</string>
    </array>
    <key>RunAtLoad</key><true/>
    <key>StartInterval</key><integer>$INTERVAL</integer>
    <key>WatchPaths</key>
    <array>
        <string>/private/var/run/resolv.conf</string>
    </array>
    <key>StandardOutPath</key><string>$LOG</string>
    <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
EOF
    plutil -lint "$PLIST.tmp" >/dev/null
    chown root:wheel "$PLIST.tmp"
    chmod 644 "$PLIST.tmp"
    mv -f "$PLIST.tmp" "$PLIST"
}

enable(){
    need_root
    trusted_repo
    command -v pfctl >/dev/null || die "pfctl is missing"
    say "resident=$RESIDENT (uid $(id -u "$RESIDENT"))  rules=$RULES  anchor=$ANCHOR  job=$LABEL"

    say "1/4  render and check the rules"
    TMP="$(mktemp)"
    policy render --format pf > "$TMP" || die "rendering failed; nothing changed"
    if ! out="$(pfctl -n -a "$ANCHOR" -f "$TMP" 2>&1)"; then
        printf '%s\n' "$out" | quiet >&2
        die "pf refused the rendered rules; nothing changed"
    fi
    sed -nE 's/^# {1,3}(dns|decks|gateway|answer) /  allow \1 /p' "$TMP"

    say "2/4  install $RULES and the loader $LOADER"
    install -d -o root -g wheel -m 755 "$RULES_DIR" "$LIBEXEC"
    install -o root -g wheel -m 644 "$TMP" "$RULES"
    install -o root -g wheel -m 755 "$LOADER_SRC" "$LOADER"

    say "3/4  load it now, at every boot and every minute ($LABEL)"
    /bin/bash "$LOADER" "$RULES" "$ANCHOR" "$TOKEN" "$STATE" || die "the loader found the policy not in effect (above); see $LOG"
    write_plist
    launchctl bootout "system/$LABEL" 2>/dev/null || true
    launchctl bootstrap system "$PLIST" || die "launchctl did not load $PLIST"

    say "4/4  probe as $RESIDENT (a connect per target, no bytes sent; one resolver query)"
    if policy probe | sed 's/^/  /'; then
        say "done. $RESIDENT reaches the internet and its allowlist; this Mac and local networks refuse it."
        say "the daily boundary audit (scripts/boundary-audit.py) checks it from now on."
        say "status: sudo bash deploy/enable-resident-netpolicy.sh --status    rollback: ... --rollback"
    else
        say "WARNING: a probe failed (above). The rules are loaded. If the EA's own needs are refused," >&2
        say "  roll back with: sudo bash deploy/enable-resident-netpolicy.sh --rollback" >&2
        exit 1
    fi
}

status(){
    local token
    need_root --status
    trusted_repo
    echo "== job =="
    if launchctl print "system/$LABEL" >/dev/null 2>&1; then
        launchctl print "system/$LABEL" | awk '/^\t(state|last exit code|run interval) = / {sub(/^\t/, "  "); print}'
    else
        echo "  $LABEL: not loaded"
    fi
    echo "== pf =="
    pfctl -s info 2>/dev/null | sed -n '1s/^/  /p'
    token="$(cat "$TOKEN" 2>/dev/null || true)"
    if [ -n "$token" ] && grep -qx "$token" <<< "$(pfctl -s References 2>/dev/null | awk '{print $3}')"; then
        echo "  the policy's enable reference is held"
    else
        echo "  the policy holds no enable reference (the job takes one again within five minutes)"
    fi
    echo "== anchor $ANCHOR (counters) =="
    pfctl -a "$ANCHOR" -s rules -v 2>&1 | quiet | sed 's/^/  /' || true
    echo "== rules file =="
    if [ -f "$RULES" ]; then
        ls -l "$RULES" | sed 's/^/  /'
        policy drift --file "$RULES" | sed 's/^/  /' || true
    else
        echo "  $RULES missing"
    fi
    echo "== probes as $RESIDENT =="
    policy probe | sed 's/^/  /' || true
    echo "== what the loader found ($STATE) =="
    sed 's/^/  /' "$STATE" 2>/dev/null || echo "  no state yet"
    echo "== the loader's last lines ($LOG) =="
    tail -5 "$LOG" 2>/dev/null | sed 's/^/  /' || true
}

rollback(){
    need_root --rollback
    say "rolling back the resident's network policy"
    launchctl bootout "system/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    pfctl -a "$ANCHOR" -F all >/dev/null 2>&1 || true
    if [ -s "$TOKEN" ]; then
        pfctl -X "$(cat "$TOKEN")" >/dev/null 2>&1 || true
    fi
    rm -f "$TOKEN" "$STATE" "$RULES" "$LOADER"
    rmdir "$RULES_DIR" 2>/dev/null || true
    local f
    chmod -a "user:$RESIDENT deny list,search,readattr,readextattr,readsecurity,file_inherit,directory_inherit" \
        /Library/Tailscale 2>/dev/null || true
    for f in /Library/Tailscale/* /var/run/tailscaled.socket; do
        [ -e "$f" ] || continue
        chmod -a "user:$RESIDENT deny read" "$f" 2>/dev/null || true
        chmod -a "user:$RESIDENT inherited deny read,execute,readattr,readextattr,readsecurity" "$f" 2>/dev/null || true
        chmod -a "user:$RESIDENT deny write,append" "$f" 2>/dev/null || true
    done
    if [ -n "$(pfctl -a "$ANCHOR" -s rules 2>/dev/null)" ]; then
        die "the anchor $ANCHOR still has rules"
    fi
    say "done: the job, the anchor's rules, the enable reference, $RULES and the deny entries on Tailscale's local API are gone; $RESIDENT's connections are as before."
}

AUDIT_AFTER=""
case "${1:-}" in
    ""|--enable) AUDIT_AFTER=1; enable ;;
    --status)    status ;;
    --rollback)  AUDIT_AFTER=1; rollback ;;
    --print)     shift; [ "$(id -u)" -ne 0 ] || trusted_repo; policy render --format pf "$@" ;;
    *) echo "usage: sudo bash deploy/enable-resident-netpolicy.sh [--enable|--status|--rollback] | bash deploy/enable-resident-netpolicy.sh --print [--facts FILE]" >&2; exit 2 ;;
esac
rc=$?
# The helper is code root runs: only from a checkout the resident cannot replace.
if [ "$rc" = 0 ] && [ -n "$AUDIT_AFTER" ]; then
    if ( trusted_repo ) >/dev/null 2>&1; then
        . "$REPO_DIR/deploy/audit-refresh.sh"
        audit_refresh "" "$REPO_DIR"
    else
        echo "[audit] run  python3 $REPO_DIR/scripts/boundary-audit.py  yourself, so the status light follows this step" >&2
    fi
fi
exit "$rc"
