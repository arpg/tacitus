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
# changes. A TCP connect to this host or a local network is refused (reset
# at once to another host; to this host it runs to its timeout), a UDP
# datagram there is dropped, and the internet stays open.
#
# Persistent: the rules file /etc/ea/resident-netpolicy.pf, the root-owned
# loader /usr/local/libexec/ea-resident-netpolicy-load.sh and the
# LaunchDaemon <prefix>.ea-resident-netpolicy, which runs the loader at
# boot, every five minutes and when the resolver's file changes (a network
# or the tailnet came up, so this Mac may have a new address for pf's
# `self`). The loader keeps a pf enable reference of
# its own (so pf is on again within five minutes of another program's
# `pfctl -d`), loads the rules again (so `self` follows this host's
# addresses), and fails closed: a rules file that is missing, not root's
# alone, or refused by pf gives way to a fallback that refuses every local
# range with no allowlist, and the job's exit status says so.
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
LOG=/var/log/ea-resident-netpolicy.log
ANCHOR=com.apple/250.ea-resident
INTERVAL=300
# The label prefix the services have: an install under the legacy prefix
# keeps it (preprocessor/launchd_labels.py).
PREFIX=org.ea-system
for _n in ea-chat-bot ea-mail-mediator; do
    if [ -f "$LAUNCHD/edu.colorado.$_n.plist" ]; then PREFIX=edu.colorado; fi  # legacy-launchd-label
done
LABEL="$PREFIX.ea-resident-netpolicy"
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

# A python3 of 3.10 or newer with the install's packages (the renderer reads
# the deck and gateway ports from their modules): the one install.sh chose
# for the owner, else Homebrew's. Apple's /usr/bin/python3 is 3.9.
pick_py(){
    local home="" p
    [ -n "${SUDO_USER:-}" ] && home="$(dscl . -read "/Users/$SUDO_USER" NFSHomeDirectory 2>/dev/null | awk '{print $2}')"
    for p in ${home:+"$home/.local/share/ea-system/bin/python3"} "$REPO_DIR/.venv/bin/python3" \
             /opt/homebrew/opt/python@3.12/libexec/bin/python3 /opt/homebrew/opt/python@3.13/libexec/bin/python3 \
             /usr/local/opt/python@3.12/libexec/bin/python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 \
             "$(command -v python3 || true)"; do
        if [ -n "$p" ] && [ -x "$p" ] && "$p" -I -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
            echo "$p"; return 0
        fi
    done
    return 1
}
# EA_NETPOLICY_PY: only a test names it (sudo resets the environment).
PY="${EA_NETPOLICY_PY:-$(pick_py || true)}"
policy(){ [ -n "$PY" ] || die "no python3 3.10 or newer: run ./install.sh first"; "$PY" -I "$POLICY_PY" "$@"; }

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

    say "3/4  load it now, at every boot and every five minutes ($LABEL)"
    /bin/bash "$LOADER" "$RULES" "$ANCHOR" "$TOKEN" || die "the loader failed (above); see $LOG"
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
    need_root --status
    trusted_repo
    echo "== job =="
    if launchctl print "system/$LABEL" >/dev/null 2>&1; then
        launchctl print "system/$LABEL" | awk '/^\t(state|last exit code|run interval) = / {sub(/^\t/, "  "); print}'
    else
        echo "  $LABEL: not loaded"
    fi
    echo "== pf =="
    pfctl -s info 2>/dev/null | head -1 | sed 's/^/  /'
    if [ -s "$TOKEN" ] && pfctl -s References 2>/dev/null | awk '{print $3}' | grep -qx "$(cat "$TOKEN")"; then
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
    rm -f "$TOKEN" "$RULES" "$LOADER"
    rmdir "$RULES_DIR" 2>/dev/null || true
    if pfctl -a "$ANCHOR" -s rules 2>/dev/null | grep -q .; then
        die "the anchor $ANCHOR still has rules"
    fi
    say "done: the job, the anchor's rules, the enable reference and $RULES are gone; $RESIDENT's connections are as before."
}

case "${1:-}" in
    ""|--enable) enable ;;
    --status)    status ;;
    --rollback)  rollback ;;
    --print)     shift; [ "$(id -u)" -ne 0 ] || trusted_repo; policy render --format pf "$@" ;;
    *) echo "usage: sudo bash deploy/enable-resident-netpolicy.sh [--enable|--status|--rollback] | bash deploy/enable-resident-netpolicy.sh --print [--facts FILE]" >&2; exit 2 ;;
esac
