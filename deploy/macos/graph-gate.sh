# graph-gate.sh: the Mac form of the parts of deploy/enable-graph-gate.sh that
# macOS does its own way. That script reads this file on a Mac and runs the
# same steps in the same order; this file is not a command of its own.
#
#   the account   ea-keys, made with dscl: hidden, an id below 500, no
#                 password, no shell, a home only it can open
#   the Python    Apple's, from the Command Line Tools: the one Python on a
#                 Mac that only root can replace. Homebrew's belongs to a
#                 person. Its packages are the pinned list in
#                 graph-gate-packages.txt, inside the gate's own tree.
#   the service   a LaunchDaemon that runs graph-gate-run.py, which makes the
#                 socket's folder, takes the gate's settings, becomes ea-keys
#                 and starts the gate in the sandbox graph-gate.sb
#   the log       the owner reads it through an access rule of his own: the
#                 main group of a person on a Mac holds every person
#
# Bash 3.2 (the one macOS ships).

# macOS's own tools only: sudo there keeps the PATH of the person who runs
# it, and a tool in a folder of theirs is not root's.
PATH=/usr/bin:/bin:/usr/sbin:/sbin
export PATH

SOCKET=/var/run/ea-gate/gate.sock
# A job no install had before the label rename, so it has the neutral
# prefix on every Mac (preprocessor/launchd_labels.py NEUTRAL_PREFIX).
GATE_LABEL=org.ea-system.ea-graph-gate
UNIT="/Library/LaunchDaemons/$GATE_LABEL.plist"
JOB_LOG=/var/log/ea-graph-gate.log
GATE_WHY="sudo tail $JOB_LOG"
PY=/Library/Developer/CommandLineTools/usr/bin/python3
# The Python version that graph-gate-packages.txt has files for.
PY_FOR=3.9
# urllib3 warns about the TLS library Apple builds its Python with.
PY_QUIET="-W ignore:urllib3"
# The gate's user has no screen, so its sign-in prints the link and the
# person opens it. The address Microsoft sends them back to is this Mac's.
LINK_WHERE="a browser on this Mac"
LINK_OPENER="/bin/echo %s"
ROOT_GROUP=wheel
GATE_PATHS="$GATE_PATHS deploy/macos/graph-gate-run.py deploy/macos/graph-gate.sb deploy/macos/graph-gate-packages.txt"

root_alone(){
    # $1: a path. It and every folder above it are root's, and no one else
    # can write them.
    local p="$1" uid mode
    while :; do
        uid="$(stat -f %u "$p" 2>/dev/null)" && mode="$(stat -f %Lp "$p" 2>/dev/null)" || return 1
        [ "$uid" = 0 ] || return 1
        [ -L "$p" ] || [ $(( 0$mode & 022 )) -eq 0 ] || return 1
        [ "$p" != / ] || return 0
        p="$(dirname "$p")"
    done
}

host_ready(){
    [ "$(uname -m)" = arm64 ] \
        || die "The Graph gate needs a Mac with Apple silicon: one of its packages has no current version for Intel. Nothing was changed."
    local version
    version="$("$PY" -I -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null)" && [ -n "$version" ] \
        || die "Apple's Python is not here. Install the Command Line Tools with xcode-select --install, then run this again. Nothing was changed."
    root_alone "$PY" && root_alone "$(readlink -f "$PY")" \
        || die "$PY can be changed by a user other than root, so the gate does not run on it. Install the Command Line Tools again, then run this again. Nothing was changed."
    # Checked here and not left to pip, whose failure reads as a network one.
    [ "$version" = "$PY_FOR" ] \
        || die "Apple's Python on this Mac is $version, and this version of the gate needs $PY_FOR. Nothing was changed. If the gate is installed here, Outlook mail is off until an update supports the new Python. To get mail back now: sudo bash deploy/enable-graph-gate.sh --rollback"
}
packages_ready(){ :; }   # finish_tree puts them in the gate's own tree
passkey_package_ready(){
    "$PY" -I -c '
import sys
sys.path.insert(0, sys.argv[1])
import release_packages, cryptography' "$GATE_TREE/preprocessor" 2>/dev/null \
        || die "The gate's packages do not load. Run first: sudo bash deploy/enable-graph-gate.sh --update"
}

free_id(){
    # An id that no user and no group has, below the ids of people (501 up).
    local used n
    used="$( { dscl . -list /Users UniqueID; dscl . -list /Groups PrimaryGroupID; } | awk '{print $NF}')"
    n=498
    while [ "$n" -gt 400 ]; do
        case "
$used
" in *"
$n
"*) n=$((n - 1)) ;; *) echo "$n"; return 0 ;; esac
    done
    return 1
}
account_value(){ dscl . -read "$1" "$2" 2>/dev/null | awk '{print $2; exit}'; }
make_account(){
    # Each value is set again on a repair, so a half-made account is finished.
    local uid gid i
    gid="$(account_value "/Groups/$GATE_USER" PrimaryGroupID)"
    uid="$(account_value "/Users/$GATE_USER" UniqueID)"
    [ -n "$gid" ] || gid="${uid:-$(free_id)}"
    [ -n "$uid" ] || uid="$gid"
    [ -n "$uid" ] && [ "$uid" -gt 0 ] && [ "$uid" -lt 500 ] && [ "$gid" -gt 0 ] && [ "$gid" -lt 500 ] \
        || die "Could not make the user $GATE_USER: it needs an id of its own below 500. Nothing of yours was changed."
    dscl . -create "/Groups/$GATE_USER" \
        && dscl . -create "/Groups/$GATE_USER" PrimaryGroupID "$gid" \
        && dscl . -create "/Groups/$GATE_USER" RealName "EA Graph gate" \
        && dscl . -create "/Users/$GATE_USER" \
        && dscl . -create "/Users/$GATE_USER" UserShell /usr/bin/false \
        && dscl . -create "/Users/$GATE_USER" RealName "EA Graph gate" \
        && dscl . -create "/Users/$GATE_USER" UniqueID "$uid" \
        && dscl . -create "/Users/$GATE_USER" PrimaryGroupID "$gid" \
        && dscl . -create "/Users/$GATE_USER" NFSHomeDirectory "$GATE_HOME" \
        && dscl . -create "/Users/$GATE_USER" IsHidden 1 \
        && dscl . -create "/Users/$GATE_USER" Password '*' \
        || die "Could not make the user $GATE_USER."
    dscacheutil -flushcache 2>/dev/null
    for i in 1 2 3 4 5 6 7 8 9 10; do
        [ "$(id -u "$GATE_USER" 2>/dev/null)" = "$uid" ] && break
        sleep 1
    done
    [ "$(id -u "$GATE_USER" 2>/dev/null)" = "$uid" ] || die "The user $GATE_USER was made, but macOS does not know it yet. Run this again."
    # A Mac has no /var/lib or /opt of its own.
    [ -d "$(dirname "$GATE_HOME")" ] || install -d -o root -g wheel -m 755 "$(dirname "$GATE_HOME")"
    [ -d "$(dirname "$GATE_TREE")" ] || install -d -o root -g wheel -m 755 "$(dirname "$GATE_TREE")"
}
make_log_dir(){
    # The owner reads the log and cannot change it. New files take the rule.
    install -d -o "$GATE_USER" -g "$GATE_USER" -m 700 "$GATE_LOG_DIR"
    chmod -N "$GATE_LOG_DIR"
    chmod +a "user:$REAL_USER allow list,search,readattr,readextattr,readsecurity,file_inherit,directory_inherit" "$GATE_LOG_DIR" \
        || die "Could not let $REAL_USER read $GATE_LOG_DIR."
    # The job's own output: launchd opens it as root, so its folder is root's.
    [ -f "$JOB_LOG" ] || install -o root -g wheel -m 600 /dev/null "$JOB_LOG"
}

finish_tree(){
    # $1: the new tree, root's already. It takes the pinned packages and
    # must load as the gate's user before it goes in place.
    local new="$1"
    say "  installing the gate's packages (the pinned list)"
    if ! env -i PATH=/usr/bin:/bin HOME=/var/root "$PY" -I -m pip install --isolated --quiet --quiet \
            --disable-pip-version-check --no-cache-dir --no-deps --require-hashes --only-binary :all: \
            --target "$new/.packages" -r "$new/deploy/macos/graph-gate-packages.txt"; then
        rm -rf "$new"; die "Could not install the gate's packages. Your sign-in is where it was. Check the internet connection, then run this again."
    fi
    "$PY" -I -c '
import json, sys
sys.path.insert(0, sys.argv[1] + "/preprocessor")
import release_packages as r
with open(sys.argv[1] + "/" + r.MANIFEST, "w") as f:
    json.dump(r.interpreter(), f)' "$new" || { rm -rf "$new"; die "Could not record the gate's packages."; }
    if [ -n "$(find "$new" -type l -print -quit)" ]; then
        rm -rf "$new"; die "A package holds a link; the gate does not install it."
    fi
    chown -R "root:$ROOT_GROUP" "$new"
    chmod -R u=rwX,go=rX "$new"
    if ! sudo -u "$GATE_USER" env -i PATH=/usr/bin:/bin HOME="$GATE_HOME" EA_DIR="$GATE_HOME/.ea" EA_GRAPH_GATE=server \
            "$PY" -I $PY_QUIET -c '
import sys
sys.path.insert(0, sys.argv[1])
import graph_gate, graph_client, msal, requests, cryptography' "$new/preprocessor"; then
        rm -rf "$new"; die "The gate's code does not load on this Mac. Your sign-in is where it was."
    fi
}

gate_state(){
    [ -f "$UNIT" ] || { echo "not installed"; return 0; }
    if launchctl print "system/$GATE_LABEL" 2>/dev/null | grep '^[[:space:]]*pid = ' >/dev/null; then
        echo active
    else
        echo inactive
    fi
}
gate_stop(){
    launchctl bootout "system/$GATE_LABEL" 2>/dev/null
    local i
    for i in $(seq 1 60); do
        launchctl print "system/$GATE_LABEL" >/dev/null 2>&1 || break
        sleep 0.5
    done
    # The old gate's socket answers no one; the next gate makes its own.
    rm -f "$SOCKET"
}
# launchd starts each job whose file is there, so the file goes. It goes last:
# a rollback that stops half-way leaves a gate that --update starts again.
gate_off(){ gate_stop; }
gate_remove(){ rm -f "$UNIT"; }
gate_start(){
    gate_stop
    launchctl enable "system/$GATE_LABEL"
    /bin/bash "$SRC/deploy/macos/launchd-reload.sh" "$GATE_LABEL" "$UNIT" --wait 30
}
gate_last_words(){ tail -n 15 "$JOB_LOG" 2>/dev/null; }

write_unit(){
    cat > "$UNIT.tmp" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- Written by deploy/enable-graph-gate.sh. Do not edit; re-run it. The
     program starts as root, makes the socket's folder and becomes $GATE_USER. -->
<plist version="1.0">
<dict>
    <key>Label</key><string>$GATE_LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$PY</string>
        <string>-I</string>
        <string>$GATE_TREE/deploy/macos/graph-gate-run.py</string>
    </array>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><true/>
    <key>ThrottleInterval</key><integer>5</integer>
    <key>StandardOutPath</key><string>$JOB_LOG</string>
    <key>StandardErrorPath</key><string>$JOB_LOG</string>
</dict>
</plist>
EOF
    plutil -lint "$UNIT.tmp" >/dev/null || die "Could not write the gate's service."
    chown root:wheel "$UNIT.tmp"; chmod 644 "$UNIT.tmp"
    mv -f "$UNIT.tmp" "$UNIT"
}

restart_services(){
    local n label
    for n in ea-mail-mediator ea-chat-bot; do
        label="org.ea-system.$n"
        if [ -f "/Library/LaunchDaemons/edu.colorado.$n.plist" ]; then label="edu.colorado.$n"; fi  # legacy-launchd-label
        launchctl print "system/$label" >/dev/null 2>&1 || continue
        launchctl kickstart -k "system/$label" >/dev/null 2>&1 && say "  restarted $n"
    done
}
