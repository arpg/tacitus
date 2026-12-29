#!/bin/bash
# tool-gateway.sh: the owner's tool gateway (preprocessor/tool_gateway.py) as
# a LaunchDaemon. deploy/enable-tool-gateway.sh hands over to it on a Mac:
#
#     sudo bash deploy/enable-tool-gateway.sh              # install + start
#     bash deploy/enable-tool-gateway.sh --status          # is it up
#     bash deploy/enable-tool-gateway.sh --restart         # new code, no root
#     sudo bash deploy/enable-tool-gateway.sh --rollback   # stop + remove
#
# One root-owned plist and no other file: launchd runs /opt/ea-system's copy
# as the owner and starts it again when it ends. The gateway binds 127.0.0.1
# and reads the endpoint's key and its own token from the owner's private
# folder, so the plist holds no secret. --restart needs no sudoers rule: the
# process is the owner's own, so he may end it and launchd starts it again.
# The updater and deploy.sh use it; it says nothing on a Mac with no gateway.
set -euo pipefail

fail() { echo "FAIL: $*" >&2; exit 1; }
[ "$(uname -s)" = Darwin ] || fail "macOS only; on Linux run deploy/enable-tool-gateway.sh"

SRC="$(cd "$(dirname "$0")/../.." && pwd)"
LIVE=/opt/ea-system
PLISTS=/Library/LaunchDaemons
# launchd labels: a new install uses the neutral prefix; an install
# deployed under the legacy prefix keeps it (preprocessor/launchd_labels.py).
LABEL_PREFIX=org.ea-system
for _n in ea-chat-bot ea-mail-mediator; do
    if [ -f "$PLISTS/edu.colorado.$_n.plist" ]; then LABEL_PREFIX=edu.colorado; fi  # legacy-launchd-label
done
LABEL=$LABEL_PREFIX.ea-tool-gateway
PLIST="$PLISTS/$LABEL.plist"

need_root() {
    [ "$(id -u)" = 0 ] || fail "run with sudo:  sudo bash $SRC/deploy/enable-tool-gateway.sh${1:+ $1}"
}
job_pid() { launchctl print "system/$LABEL" 2>/dev/null | awk -F' = ' '/^\tpid = / && !n++ {print $2}' || true; }
home_of() { dscl . -read "/Users/$1" NFSHomeDirectory 2>/dev/null | awk '{print $2}'; }

ACTION="${1:-}"
case "$ACTION" in
    --rollback)
        need_root --rollback
        launchctl bootout "system/$LABEL" 2>/dev/null || true
        rm -f "$PLIST"
        echo "removed $LABEL"
        exit 0 ;;
    --restart) [ -f "$PLIST" ] && [ -n "$(job_pid)" ] || exit 0 ;;
    --status|"") ;;
    *) fail "unknown option $ACTION" ;;
esac
[ -n "$ACTION" ] || need_root

OWNER="$(id -un)"
[ "$OWNER" != root ] || OWNER="${SUDO_USER:-root}"
[ "$OWNER" != root ] || fail "run with sudo from the owner account"
OWNER_HOME="$(home_of "$OWNER")"
EABOT_HOME="$(home_of ea-bot || true)"
[ -n "$EABOT_HOME" ] || fail "no ea-bot user; run ./setup.sh first"
PRIV="$OWNER_HOME/.ea-private"
LOG="$PRIV/logs/$LABEL.launchd.log"
# The interpreter, chosen as install-services.sh chooses it.
PY=""
for _py in "$SRC/.venv/bin/python3" "$OWNER_HOME/.local/share/ea-system/bin/python3" \
           /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    if [ -x "$_py" ]; then PY="$_py"; break; fi
done
[ -n "$PY" ] || fail "no python3 3.10+; run ./install.sh first"

ask() {   # the gateway's own status verb, as the owner
    if [ "$(id -u)" = 0 ]; then set -- sudo -u "$OWNER"; else set --; fi
    ${1+"$@"} env -i HOME="$OWNER_HOME" PATH=/usr/bin:/bin "$PY" "$LIVE/preprocessor/tool_gateway.py" status
}
answers() {   # up to 20 s, from a process other than $1
    local pid
    for _ in $(seq 1 20); do
        sleep 1
        pid="$(job_pid)"
        [ -n "$pid" ] && [ "$pid" != "${1:-}" ] || continue
        case "$(ask 2>/dev/null)" in *'"up": true'*) return 0 ;; esac
    done
    return 1
}

case "$ACTION" in
    --status)
        pid="$(job_pid)"
        if [ -n "$pid" ]; then echo "$LABEL runs (pid $pid)"
        elif [ -f "$PLIST" ]; then echo "$LABEL is installed but does not run; its log: $LOG"
        else echo "$LABEL is not installed"; fi
        ask
        exit 0 ;;
    --restart)
        old="$(job_pid)"
        kill "$old" 2>/dev/null && answers "$old" && { echo "the tool gateway restarted and answers"; exit 0; }
        fail "the tool gateway did not restart; run: sudo launchctl kickstart -k system/$LABEL" ;;
esac

[ -f "$PRIV/remote-llm.json" ] || fail "$PRIV/remote-llm.json is missing: no endpoint to gate"
[ -f "$LIVE/preprocessor/tool_gateway.py" ] || fail "no $LIVE; run sudo bash $SRC/deploy/macos/install-services.sh first"

install -d -o "$OWNER" -g "$(id -gn "$OWNER")" -m 700 "$PRIV/logs"
[ -e "$LOG" ] || install -o "$OWNER" -g "$(id -gn "$OWNER")" -m 600 /dev/null "$LOG"
cat > "$PLIST.tmp" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- Written by deploy/macos/tool-gateway.sh. Do not edit; re-run it. -->
<plist version="1.0">
<dict>
    <key>Label</key><string>$LABEL</string>
    <key>UserName</key><string>$OWNER</string>
    <key>InitGroups</key><true/>
    <key>ProgramArguments</key>
    <array>
        <string>$PY</string>
        <string>$LIVE/preprocessor/tool_gateway.py</string>
        <string>serve</string>
    </array>
    <key>WorkingDirectory</key><string>$LIVE</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>HOME</key><string>$OWNER_HOME</string>
        <key>EA_DIR</key><string>$EABOT_HOME/.ea</string>
        <key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin</string>
        <key>PYTHONUNBUFFERED</key><string>1</string>
    </dict>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><true/>
    <key>ThrottleInterval</key><integer>5</integer>
    <key>StandardOutPath</key><string>$LOG</string>
    <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
EOF
plutil -lint "$PLIST.tmp" >/dev/null || { rm -f "$PLIST.tmp"; fail "the service file is not valid; nothing changed"; }
chown root:wheel "$PLIST.tmp"; chmod 644 "$PLIST.tmp"
if cmp -s "$PLIST.tmp" "$PLIST" && [ -n "$(job_pid)" ]; then
    rm -f "$PLIST.tmp"
    echo "$LABEL is already installed and runs; nothing changed"
else
    mv -f "$PLIST.tmp" "$PLIST"
    /bin/bash "$SRC/deploy/macos/launchd-reload.sh" "$LABEL" "$PLIST" || exit 1
fi
if ! answers; then
    tail -5 "$LOG" >&2
    fail "the tool gateway does not answer; its log: $LOG"
fi
echo "$LABEL runs as $OWNER on this Mac only (127.0.0.1)"
# The network policy lets ea-bot reach the gateway's port through its
# `gateway` entry; rules written without that entry need one more run.
RULES=/etc/ea/resident-netpolicy.pf
if [ -f "$RULES" ] && ! grep -qE '^# {1,3}gateway ' "$RULES"; then
    echo "next, once:  sudo bash $SRC/deploy/enable-resident-netpolicy.sh   (opens the gateway's port to ea-bot)"
fi
