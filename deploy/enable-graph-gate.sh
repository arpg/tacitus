#!/usr/bin/env bash
# enable-graph-gate.sh: move the Microsoft sign-in to the Graph gate
# (docs/security-model.md, The Graph gate).
#
# After this, no process of the owner holds a Microsoft token: not the bot,
# not a scheduled job, not a coding session at the owner's terminal. Each
# Microsoft request goes to the gate on a local socket; the gate checks it
# against a fixed list (preprocessor/graph_gate_policy.py), adds the token
# and sends it. The gate runs as its own user (ea-keys) from /opt/ea-gate,
# a tree only root can change.
#
#     sudo bash deploy/enable-graph-gate.sh              # install, in observe mode (again: repair, the mode stays)
#     sudo bash deploy/enable-graph-gate.sh --enforce    # refuse what the list refuses
#     sudo bash deploy/enable-graph-gate.sh --observe    # back to observe mode
#     sudo bash deploy/enable-graph-gate.sh --update     # install the live version's gate and list again
#     sudo bash deploy/enable-graph-gate.sh --update --from-checkout   # this checkout's commit instead (to step back)
#     sudo bash deploy/enable-graph-gate.sh --sign-in    # a new Microsoft sign-in, as the gate, at this terminal
#     sudo bash deploy/enable-graph-gate.sh --chat-sign-in on|off   # let the chat sign the gate in again (off by default)
#     sudo bash deploy/enable-graph-gate.sh --passkey    # install the passkey you made in the web app (Settings)
#     sudo bash deploy/enable-graph-gate.sh --passkey-remove CODE|all   # a lost device: take its passkey out
#     sudo bash deploy/enable-graph-gate.sh --pass-hours N   # how long one confirmed send covers the next ones (0: never)
#     sudo bash deploy/enable-graph-gate.sh --status     # show the state (no sudo needed)
#     sudo bash deploy/enable-graph-gate.sh --rollback   # give the sign-in back to the owner
#
# Observe mode sends what the list would refuse and marks the line in
# /var/log/ea-gate/gate.log ("verdict":"observed"). Run a day or two in
# observe mode, read those lines, then --enforce.
#
# A normal deploy needs no sudo after this. Only a change to the gate or
# its list does (--update); the daily boundary audit says when the
# installed gate differs from the live version's.
#
# The order protects the mail: the token files are copied to the gate
# first, the gate must answer "signed in" to the owner, and only then are
# the owner's copies removed. A failure before that point leaves the owner's
# files as they were and the gate stopped.
#
# The gate signs in with graph_client's own code, so a registered app, the
# published app and a confidential client all work. A sign-in that comes
# from an owner plugin's auth source (no MSAL cache) is not moved yet: the
# script stops and says so.
#
# On a Mac the same command does the same steps in the same order; the parts
# macOS does its own way (the account, the service, the Python) are in
# deploy/macos/graph-gate.sh, which this script reads there.
set -uo pipefail

REAL_USER="${SUDO_USER:-$(id -un)}"
REAL_HOME="$(eval echo ~"$REAL_USER")"
REAL_UID="$(id -u "$REAL_USER")"
REAL_GROUP="$(id -gn "$REAL_USER")"
SRC="$(cd "$(dirname "$0")/.." && pwd)"
ASKED="$*"
EA_BOT_HOME="$(eval echo ~ea-bot 2>/dev/null || echo /home/ea-bot)"
# The auth directory's physical path, from ea-bot's home; every step in it
# happens inside the directory, entered and checked (deploy/tree-custody.sh).
AUTH="$(cd -P -- "$EA_BOT_HOME" 2>/dev/null && pwd -P)/.ea/auth"
. "$SRC/deploy/tree-custody.sh"
# The daily boundary audit, run once more when a step that changes its result ends well.
. "$SRC/deploy/audit-refresh.sh"

GATE_USER=ea-keys
GATE_HOME=/var/lib/ea-keys
GATE_AUTH="$GATE_HOME/.ea/auth"
GATE_TREE=/opt/ea-gate
GATE_ETC=/etc/ea-gate
GATE_ENV="$GATE_ETC/gate.env"
MARKER="$GATE_ETC/enabled"
# The public halves of the owner's passkeys: root writes the file, the gate
# reads it, and no other user can do either.
PASSKEYS="$GATE_ETC/passkeys.json"
PENDING="$REAL_HOME/.ea-private/gate-passkey-pending.json"
GATE_LOG_DIR=/var/log/ea-gate
SOCKET=/run/ea-gate/gate.sock
UNIT=/etc/systemd/system/ea-graph-gate.service
PY=/usr/bin/python3
TOKENS="msal_token_cache.json msal_tokens.json"
# What the gate's tree holds: graph_client and every module its import
# reaches (mail_links takes card_text from botcore). tests/test_graph_gate.py
# imports graph_client from a copy of exactly these.
GATE_PATHS="preprocessor botcore"
ROOT_GROUP=root
PY_QUIET=""
# The commit install_tree takes the code from, and the repository that holds
# it: this checkout's HEAD, or the live release's commit (gate_source).
LIVE=/opt/ea-system
GATE_REPO="$SRC"
GATE_REF=HEAD
FROM_CHECKOUT=""
# Where a gate that does not start says why.
GATE_WHY="journalctl -u ea-graph-gate"
# The sign-in: where its link opens, and what opens it (none: Python's own).
LINK_WHERE="any browser"
LINK_OPENER=""

red(){ printf '\033[31m%s\033[0m\n' "$*"; }
grn(){ printf '\033[32m%s\033[0m\n' "$*"; }
say(){ printf '%s\n' "$*"; }
die(){ red "$*"; exit 1; }

# What differs by system. deploy/macos/graph-gate.sh has the Mac form of each.
host_ready(){
    [ "$(uname -s)" = Linux ] && command -v systemctl >/dev/null \
        || die "The Graph gate is installed on Linux with systemd, or on a Mac."
}
packages_ready(){
    # The gate runs on the system Python with root's packages only (-I): a
    # package in a user's own directory is code that user can change.
    if ! "$PY" -I -c 'import msal, requests' 2>/dev/null; then
        if command -v apt-get >/dev/null; then
            say "  installing python3-msal and python3-requests (the gate's two libraries)"
            apt-get install -y python3-msal python3-requests >/dev/null \
                || die "Could not install python3-msal and python3-requests."
        fi
        "$PY" -I -c 'import msal, requests' 2>/dev/null \
            || die "The system Python has no msal or requests package. Install both for all users, then run this again."
    fi
}
passkey_package_ready(){
    # The signature check of a passkey is the system's cryptography package.
    if ! "$PY" -I -c 'import cryptography' 2>/dev/null; then
        command -v apt-get >/dev/null && apt-get install -y python3-cryptography >/dev/null
        "$PY" -I -c 'import cryptography' 2>/dev/null \
            || die "The system Python has no cryptography package. Install it for all users, then run this again."
    fi
}
make_account(){
    if ! id "$GATE_USER" >/dev/null 2>&1; then
        useradd --system --user-group --home-dir "$GATE_HOME" --shell /usr/sbin/nologin "$GATE_USER" \
            || die "Could not make the user $GATE_USER."
    fi
}
make_log_dir(){
    # The owner reads the log and cannot change it: the directory and the
    # file are the gate's, the owner's group may read (the set-group-id bit
    # gives each new file the directory's group).
    install -d -o "$GATE_USER" -g "$REAL_GROUP" -m 2750 "$GATE_LOG_DIR"
}
finish_tree(){ :; }   # $1: the new tree, root's already, before it goes in place
gate_state(){ systemctl is-active ea-graph-gate 2>/dev/null || true; }
gate_stop(){ systemctl stop ea-graph-gate 2>/dev/null; }
gate_off(){ gate_stop; systemctl disable ea-graph-gate >/dev/null 2>&1; }
gate_remove(){ :; }   # after a rollback: what must not stay (the Linux unit stays, disabled)
gate_start(){
    systemctl enable ea-graph-gate >/dev/null 2>&1
    systemctl restart ea-graph-gate
}
gate_last_words(){ journalctl -u ea-graph-gate -n 15 --no-pager 2>/dev/null; }
restart_services(){
    local u
    for u in ea-mail-mediator ea-chat-bot; do
        systemctl try-restart "$u" 2>/dev/null && say "  restarted $u"
    done
    say "  Restart your own long-running jobs too (the dashboard: systemctl --user restart ea-dashboard)."
}

need_root(){ [ "$(id -u)" = 0 ] || die "Run this with sudo."; }

gate_info(){
    # The gate's account of itself, asked as the owner. Prints the JSON.
    local as=""
    [ "$(id -un)" = "$REAL_USER" ] || as="sudo -u $REAL_USER"
    $as "$PY" -I -c '
import json, sys
sys.path.insert(0, sys.argv[1])
import graph_gate_client as c
print(json.dumps(c.info(fresh=True)))' "$GATE_TREE/preprocessor" 2>/dev/null
}

info_field(){ "$PY" -I -c 'import json,sys; print(json.loads(sys.argv[1] or "{}").get(sys.argv[2], ""))' "$1" "$2" 2>/dev/null; }

status(){
    say "Graph gate"
    if [ -e "$MARKER" ]; then say "  installed:  yes ($MARKER)"; else say "  installed:  no"; fi
    say "  service:    $(gate_state)"
    # The mode comes from the gate itself: the owner cannot read its
    # settings file.
    local got; got="$(gate_info)"
    say "  mode:       $(info_field "$got" mode)"
    say "  tree:       $GATE_TREE at $(cat "$GATE_TREE/COMMIT" 2>/dev/null || echo '?')"
    say "  signed in:  $(info_field "$got" signed_in) $(info_field "$got" account)"
    if [ -n "$(info_field "$got" passkeys_unusable)" ]; then
        say "  passkeys:   $PASSKEYS cannot be used, so in enforce mode nothing is sent. Put a sound copy of it back, or move it away and add each passkey again."
    else
        say "  passkeys:   $(info_field "$got" passkeys) (with one or more, a send needs your device to confirm it)"
    fi
    if [ -n "$(info_field "$got" signin)" ]; then say "  chat sign-in: on (connect Outlook signs the gate in again)"
    else say "  chat sign-in: off (the gate is signed in again here: --sign-in)"; fi
    say "  day pass:   $(info_field "$got" pass_hours) hour(s) (after one confirmed send, the same device sends without a prompt for this long; 0: never)"
    local left
    left="$( (tc_enter "$AUTH" && for t in $TOKENS; do [ -e "./$t" ] && printf ' %s' "$t"; done) 2>/dev/null)"
    say "  token files still the owner's:${left:- none}"
    if [ -r "$GATE_LOG_DIR/gate.log" ]; then
        say "  log:        $(grep -c . "$GATE_LOG_DIR/gate.log") line(s), $(grep -c '"verdict":"observed"' "$GATE_LOG_DIR/gate.log") observed, $(grep -c '"verdict":"refused"' "$GATE_LOG_DIR/gate.log") refused"
    fi
}

live_commit(){
    # The commit of the release that $LIVE links to, as the updater wrote it.
    # Nothing on the way to it may be another user's, or open to one.
    local tree loose commit
    tree="$(cd -P -- "$LIVE" 2>/dev/null && pwd -P)" || return 1
    loose="$(find "$(dirname "$LIVE")" "$LIVE" "$(dirname "$tree")" "$tree" "$tree/.deployed-commit" -prune \
        \( \( ! -user 0 ! -user "$REAL_UID" \) -o \( ! -type l \( -perm -020 -o -perm -002 \) \) \) -print 2>&1)"
    [ -z "$loose" ] && [ ! -L "$tree/.deployed-commit" ] || return 1
    commit="$(sudo -u "$REAL_USER" cat "$tree/.deployed-commit" 2>/dev/null)" || return 1
    case "$commit" in *[!0-9a-f]*) return 1 ;; esac
    [ "${#commit}" -ge 7 ] && printf '%s\n' "$commit"
}

gate_source(){
    # Where $LIVE is the updater's link to a release, the gate is that
    # release's, as the daily audit compares it (scripts/boundary-audit.py,
    # _reference): its commit, from this checkout or from the updater's own
    # copy of the history. Else this checkout's HEAD.
    local repo
    [ -L "$LIVE" ] && [ -z "$FROM_CHECKOUT" ] || return 0
    GATE_REF="$(live_commit)" \
        || die "$LIVE does not name its version in files that only you and root can change. Nothing was changed. See what is wrong: sudo bash $LIVE/deploy/apply-host.sh"
    for repo in "$SRC" "$REAL_HOME/.ea-private/update/tacitus.git"; do
        sudo -u "$REAL_USER" git -C "$repo" cat-file -e "$GATE_REF:preprocessor/graph_gate.py" 2>/dev/null \
            && { GATE_REPO="$repo"; return 0; }
    done
    die "No git history here holds the live version ($GATE_REF). Nothing was changed. Get it first, as yourself: python3 $LIVE/scripts/update.py check  Then run this again${ASKED:+ with $ASKED}, from your git checkout if it still says this."
}

preflight(){
    host_ready
    gate_source
    # install_tree takes the code from this commit. /opt/ea-system is a copy
    # with no git data.
    sudo -u "$REAL_USER" git -C "$GATE_REPO" cat-file -e "$GATE_REF:preprocessor/graph_gate.py" 2>/dev/null \
        || die "$SRC holds no git commit with the gate's code. Nothing was changed. Run the script from your git checkout: sudo bash <your git checkout>/deploy/enable-graph-gate.sh${ASKED:+ $ASKED}"
    packages_ready
}

preflight_passkey(){
    passkey_package_ready
    [ -f "$GATE_TREE/preprocessor/graph_gate_passkey.py" ] \
        || die "The installed gate is older than the passkey. Run first: sudo bash deploy/enable-graph-gate.sh --update"
}

make_user(){
    make_account
    install -d -o "$GATE_USER" -g "$GATE_USER" -m 700 "$GATE_HOME" "$GATE_HOME/.ea" "$GATE_AUTH"
    make_log_dir
    install -d -o root -g "$ROOT_GROUP" -m 755 "$GATE_ETC"
}

install_tree(){
    # The gate's code: the committed GATE_PATHS (gate_source), owned by
    # root. A link in it could lead the gate to code another user can
    # change, so a tree with a link is refused. The cat takes what a Mac's
    # tar leaves unread at the end, which would end git with an error.
    local new commit
    new="$(mktemp -d /opt/ea-gate.new.XXXXXX)" || die "Could not make a directory in /opt."
    commit="$(sudo -u "$REAL_USER" git -C "$GATE_REPO" rev-parse --short "$GATE_REF")"
    # shellcheck disable=SC2086
    if ! sudo -u "$REAL_USER" git -C "$GATE_REPO" archive "$GATE_REF" $GATE_PATHS \
            | { tar -x --no-same-owner --no-same-permissions -C "$new" && cat >/dev/null; }; then
        rm -rf "$new"; die "Could not read the repo's committed tree."
    fi
    if [ -n "$(find "$new" -type l -print -quit)" ]; then
        rm -rf "$new"; die "The committed tree holds a link under $GATE_PATHS; the gate does not install it."
    fi
    printf '%s\n' "$commit" > "$new/COMMIT"
    chown -R "root:$ROOT_GROUP" "$new"
    chmod -R u=rwX,go=rX "$new"
    finish_tree "$new"
    rm -rf "$GATE_TREE.old"
    [ -e "$GATE_TREE" ] && mv "$GATE_TREE" "$GATE_TREE.old"
    mv "$new" "$GATE_TREE" || die "Could not put the new tree at $GATE_TREE."
    rm -rf "$GATE_TREE.old"
    say "  tree: $GATE_TREE at $commit"
}

write_env(){
    # $1: the mode. The sign-in settings (GRAPH_*) are copied from the
    # owner's private files once; a line already in the file stays. A
    # GRAPH_* setting that lives only in the resident's .env is not taken:
    # add it to this file by hand.
    local mode="$1" tmp
    tmp="$(mktemp "$GATE_ETC/.gate.env.XXXXXX")"
    {
        printf 'EA_GATE_MODE=%s\n' "$mode"
        printf 'EA_GATE_ALLOW_UIDS=%s\n' "$REAL_UID"
        printf 'EA_GRAPH_GATE=server\n'
        printf 'EA_DIR=%s\n' "$GATE_HOME/.ea"
        printf 'HOME=%s\n' "$GATE_HOME"
        if [ -f "$GATE_ENV" ]; then
            # The owner's own settings stay: the sign-in, the day pass's
            # hours, the send limits and the sign-in from the chat.
            grep -a -E '^(GRAPH_[A-Z_]+|EA_GATE_PASS_HOURS|EA_GATE_SEND_PER_HOUR|EA_GATE_SEND_PER_DAY|EA_GATE_CHAT_SIGNIN)=' "$GATE_ENV" || true
        else
            # Only the owner-private files: the resident can write its own
            # .env, and the gate takes no setting from it.
            cat "$REAL_HOME/.ea-private/secrets.env" "$REAL_HOME/.ea-private/bot.env" 2>/dev/null \
                | grep -a -E '^GRAPH_[A-Z_]+=' | awk -F= '!seen[$1]++' || true
        fi
    } > "$tmp"
    chown root:"$GATE_USER" "$tmp"; chmod 640 "$tmp"
    mv "$tmp" "$GATE_ENV"
}

write_unit(){
    cat > "$UNIT" <<EOF
[Unit]
Description=EA Graph gate (holds the Microsoft sign-in; checks each request against a fixed list)
After=network-online.target
Wants=network-online.target

[Service]
User=$GATE_USER
Group=$GATE_USER
EnvironmentFile=$GATE_ENV
ExecStart=$PY -I $GATE_TREE/preprocessor/graph_gate.py
Restart=always
RestartSec=3
RuntimeDirectory=ea-gate
RuntimeDirectoryMode=0755
UMask=0027
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
RestrictNamespaces=yes
LockPersonality=yes
ReadWritePaths=$GATE_HOME $GATE_LOG_DIR

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
}

restart_gate(){
    gate_start || return 1
    local i
    for i in $(seq 1 40); do [ -S "$SOCKET" ] && return 0; sleep 0.25; done
    return 1
}

signed_in(){ [ "$(info_field "$(gate_info)" signed_in)" = True ]; }
renews(){
    # Signed in, and nothing kept the gate from a token ("why").
    local got; got="$(gate_info)"
    [ "$(info_field "$got" signed_in)" = True ] && [ -z "$(info_field "$got" why)" ]
}
answers(){ [ "$(info_field "$(gate_info)" ok)" = True ]; }

restart_clients(){
    # Processes that started before the move still hold the old token in
    # memory; a restart makes them ask the gate.
    restart_services
}

auth_is_owners(){ [ "$(tc_uid .)" = "$REAL_UID" ]; }

copy_tokens(){
    # Copy each Microsoft token file the owner holds to the gate. Prints
    # the names copied. Only a plain file of the owner's with one name, in
    # an auth directory that is the owner's, is taken.
    ( tc_enter "$AUTH" && auth_is_owners || exit 0
      for t in $TOKENS; do
          [ -L "./$t" ] && continue
          [ -f "./$t" ] || continue
          [ "$(tc_uid "./$t")" = "$REAL_UID" ] && [ "$(tc_links "./$t")" = 1 ] || continue
          install -o "$GATE_USER" -g "$GATE_USER" -m 600 -- "./$t" "$GATE_AUTH/$t" && printf '%s ' "$t"
      done )
}

owner_has_tokens(){ ( tc_enter "$AUTH" && [ -f ./msal_token_cache.json ] ) 2>/dev/null; }

drop_owner_copies(){
    ( tc_enter "$AUTH" && auth_is_owners || exit 0
      for t in $TOKENS; do
          if [ -f "./$t" ] && [ ! -L "./$t" ] && [ -f "$GATE_AUTH/$t" ]; then rm -f -- "./$t"; fi
      done
      rm -f ./msal_token_cache.lock )
}

return_tokens(){
    ( tc_enter "$AUTH" && auth_is_owners || { red "  the auth directory is not the owner's; the files stay with the gate"; exit 1; }
      for t in $TOKENS; do
          if [ -f "$GATE_AUTH/$t" ]; then
              # The gate keeps its file until the owner has the whole of it,
              # and a part of one never stays in the owner's folder.
              install -o "$REAL_USER" -g "$REAL_GROUP" -m 600 -- "$GATE_AUTH/$t" "./$t" \
                  || { rm -f -- "./$t"; red "  could not copy $t to $AUTH; the gate keeps it"; exit 1; }
              rm -f -- "$GATE_AUTH/$t" && say "  returned $t"
          fi
      done )
}

enable(){
    need_root; preflight
    local mode="${1:-observe}" copied=""
    if ! owner_has_tokens && [ ! -f "$GATE_AUTH/msal_token_cache.json" ]; then
        die "No Microsoft sign-in file (msal_token_cache.json) was found. A sign-in that an owner plugin supplies is not moved to the gate yet; nothing was changed."
    fi
    say "Installing the Graph gate ($mode mode)"
    make_user
    install_tree
    write_env "$mode"
    write_unit
    copied="$(copy_tokens)"
    [ -n "$copied" ] && say "  copied to the gate: $copied"
    if ! restart_gate || ! renews; then
        gate_stop
        for t in $copied; do rm -f "$GATE_AUTH/$t"; done
        red "The gate did not start with a working sign-in. Your token files are as they were."
        gate_last_words
        exit 1
    fi
    # The gate works: the owner's copies go.
    drop_owner_copies
    : > "$MARKER"; chmod 644 "$MARKER"
    restart_clients
    grn "The Graph gate holds the Microsoft sign-in."
    say "The refresh token your user held until now is still valid at Microsoft. To end it,"
    say "sign out everywhere at https://mysignins.microsoft.com (Security info > Sign out everywhere),"
    say "then run: sudo bash deploy/enable-graph-gate.sh --sign-in"
    [ "$mode" = observe ] && say "Observe mode: read $GATE_LOG_DIR/gate.log for \"observed\" lines, then run with --enforce."
    status
}

set_mode(){
    need_root
    [ -e "$MARKER" ] || die "The Graph gate is not installed."
    write_env "$1"
    restart_gate && signed_in || die "The gate did not come back. See: $GATE_WHY"
    grn "The Graph gate is in $1 mode."
}

update(){
    # Safe to run again: each run installs the live version's tree and
    # restarts the gate; its settings (gate.env) stay as they are. A gate
    # that answers with its sign-in gone is updated all the same. $1:
    # nothing, or --from-checkout, this checkout's commit as an owner who
    # steps back asks for it.
    need_root
    case "${1:-}" in "") ;; --from-checkout) FROM_CHECKOUT=1 ;; *) die "After --update, say --from-checkout or nothing." ;; esac
    preflight
    [ -e "$MARKER" ] || die "The Graph gate is not installed."
    install_tree
    restart_gate && answers || die "The gate did not come back. See: $GATE_WHY"
    if [ "$GATE_REF" = HEAD ]; then grn "The gate runs the repo's gate and list."
    else grn "The gate runs the gate and list of the installed release."; fi
    if ! signed_in; then
        say "Its Microsoft sign-in is gone. Sign in here: sudo bash deploy/enable-graph-gate.sh --sign-in"
    fi
}

chat_sign_in(){
    # $1: on | off. The gate's sign-in from the chat (docs/security-model.md,
    # Layer 6, "A sign-in from the chat"): root's setting in gate.env, which
    # no process of the owner can write. Off by default; --update and a
    # repair keep what is set.
    need_root
    [ -e "$MARKER" ] || die "The Graph gate is not installed."
    case "${1:-}" in on|off) ;; *) die "Say on or off: sudo bash deploy/enable-graph-gate.sh --chat-sign-in on" ;; esac
    if [ "$1" = on ]; then
        [ -f "$GATE_TREE/preprocessor/graph_gate_signin.py" ] \
            || die "The installed gate is older than its sign-in from the chat. Run first: sudo bash deploy/enable-graph-gate.sh --update"
        say "With this on, you sign the gate in again from the chat: a tap on a card, a Microsoft link,"
        say "and the address your browser lands on, pasted into the chat. The gate keeps the token."
        say "What it trades: a program running as $REAL_USER that is set against you could post a sign-in"
        say "link of its own in the chat and use the address you paste to get a Microsoft token of its own."
        say "The sign-in here (--sign-in) does not depend on that account (docs/security-model.md, The Graph gate)."
        local ans
        read -r -p "Turn on the sign-in from the chat? [y/N] " ans </dev/tty || ans=""
        case "$ans" in y|Y|yes|Yes) ;; *) die "Nothing was changed." ;; esac
    fi
    gate_setting EA_GATE_CHAT_SIGNIN "$1"
    restart_gate && answers || die "The gate did not come back. See: $GATE_WHY"
    grn "The sign-in from the chat is $1."
}

sign_in(){
    need_root
    [ -d "$GATE_TREE/preprocessor" ] || die "The Graph gate is not installed."
    say "A Microsoft sign-in as the gate. Open the link it prints in $LINK_WHERE."
    # The unit's environment file, read as data, then graph_client's own
    # sign-in. A sign-in that still works is kept.
    sudo -u "$GATE_USER" env -i PATH=/usr/bin:/bin ${LINK_OPENER:+"BROWSER=$LINK_OPENER"} "$PY" -I $PY_QUIET -c '
import os, sys
for line in open(sys.argv[2]):
    key, eq, value = line.rstrip("\n").partition("=")
    if eq and key.replace("_", "").isalnum():
        os.environ[key] = value
sys.path.insert(0, sys.argv[1])
import graph_client
graph_client._SIGN_IN_REQUESTED = True
graph_client.authenticate()
print("The gate is signed in.")' "$GATE_TREE/preprocessor" "$GATE_ENV" || die "The sign-in did not finish."
    restart_gate && signed_in || die "The gate did not come back. See: $GATE_WHY"
    grn "The gate has the new sign-in."
}

gate_setting(){
    # $1=$2 in the gate's settings file, every other line kept, whatever its
    # bytes are (-a). grep gives 1 when no other line is there; more than 1
    # is a file it did not read, or a copy it did not finish, and the
    # settings stay as they are.
    local tmp rc=0
    tmp="$(mktemp "$GATE_ETC/.gate.env.XXXXXX")" || die "Nothing was changed: no new file could be made in $GATE_ETC."
    grep -a -v "^$1=" "$GATE_ENV" > "$tmp" || rc=$?
    { [ "$rc" -le 1 ] && printf '%s=%s\n' "$1" "$2" >> "$tmp" && chown root:"$GATE_USER" "$tmp" \
        && chmod 640 "$tmp" && mv "$tmp" "$GATE_ENV"; } \
        || { rm -f "$tmp"; die "$GATE_ENV could not be read or copied, so it was left as it is."; }
}

passkey_edit(){
    # $1: add | remove; stdin (add): the request the web app kept; $2
    # (remove): a code or "all". Root reads and writes the key file; the
    # request is data only. Prints the codes now installed. A key file that
    # is there and cannot be used stays as it is: the keys in it are the
    # devices a send asks for.
    "$PY" -I -c '
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
import graph_gate_passkey as pk
path, verb = sys.argv[2], sys.argv[3]
try:
    doc = json.loads(open(path, "rb").read().decode("utf-8"))
except FileNotFoundError:
    doc = {"keys": []}
except (OSError, ValueError, RecursionError):
    doc = None
held = doc.get("keys") if isinstance(doc, dict) else None
if not isinstance(held, list) or not all(pk.clean_key(e) for e in held):
    sys.exit(path + " cannot be read or is damaged, so it was left as it is. Put a sound copy of it back, or "
             "move it away and add each passkey again.")
keys = pk.load_keys(json.dumps(doc))
if verb == "add":
    new = pk.clean_key(json.loads(sys.stdin.read()))
    if new is None:
        sys.exit("the request is not a passkey")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = serialization.load_der_public_key(pk.un_b64u(new["public_key"]))
    if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != "secp256r1":
        sys.exit("the request is not a passkey the gate reads")
    if sys.argv[4] == "show":
        print(pk.code_of(new["public_key"]), new["origin"], sep="\t")
        sys.exit(0)
    keys = [k for k in keys if k["id"] != new["id"]] + [new]
elif verb == "remove":
    want = sys.argv[4].upper()
    left = [k for k in keys if want != "ALL" and pk.code_of(k["public_key"]) != want]
    if len(left) == len(keys):
        sys.exit("no installed passkey has that code")
    keys = left
if verb != "list":
    tmp = path + ".new"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o640), "w") as f:
        json.dump({"keys": keys}, f, indent=1)
    os.replace(tmp, path)
for k in keys:
    print("  ", pk.code_of(k["public_key"]), k["origin"], k["name"])
' "$GATE_TREE/preprocessor" "$PASSKEYS" "$@"
}

passkey_add(){
    need_root; preflight_passkey
    [ -e "$MARKER" ] || die "The Graph gate is not installed."
    local req shown ans
    req="$(sudo -u "$REAL_USER" cat "$PENDING" 2>/dev/null)" \
        || die "No passkey waits to be installed. Make one first: the web app, Settings, Passkey for Send."
    shown="$(printf '%s' "$req" | passkey_edit add show)" || die "Nothing was installed: the request is not a passkey, or the installed passkeys cannot be read."
    say "A passkey waits to be installed:"
    say "  code:    $(printf '%s' "$shown" | cut -f1)"
    say "  address: $(printf '%s' "$shown" | cut -f2)"
    say "The web app shows a code under Settings, Passkey for Send. Install this passkey only if the two codes are the same."
    read -r -p "Are the codes the same? [y/N] " ans </dev/tty || ans=""
    case "$ans" in y|Y|yes|Yes) ;; *) die "Nothing was installed." ;; esac
    say "Installed passkeys:"
    printf '%s' "$req" | passkey_edit add install || die "The passkey was not installed."
    chown root:"$GATE_USER" "$PASSKEYS"; chmod 640 "$PASSKEYS"
    sudo -u "$REAL_USER" rm -f "$PENDING"
    restart_gate && signed_in || die "The gate did not come back. See: $GATE_WHY"
    grn "From now on, a send needs your device to confirm it is you."
    say "A lost device: sudo bash deploy/enable-graph-gate.sh --passkey-remove CODE (or all)."
}

passkey_remove(){
    need_root
    [ -n "${1:-}" ] || die "Name the code of the passkey to remove, or all."
    say "Installed passkeys now:"
    passkey_edit remove "$1" || die "Nothing was removed."
    [ -e "$PASSKEYS" ] && { chown root:"$GATE_USER" "$PASSKEYS"; chmod 640 "$PASSKEYS"; }
    restart_gate && signed_in || die "The gate did not come back. See: $GATE_WHY"
    grn "Removed. With no passkey installed, a send needs only the Send button, as before."
}

pass_hours(){
    need_root
    [ -e "$MARKER" ] || die "The Graph gate is not installed."
    case "${1:-}" in ''|*[!0-9.]*) die "Give the hours as a number, for example 12, or 0 for a prompt at every send." ;; esac
    gate_setting EA_GATE_PASS_HOURS "$1"
    restart_gate && signed_in || die "The gate did not come back. See: $GATE_WHY"
    grn "The day pass is $1 hour(s). Every pass given before now has ended."
}

rollback(){
    need_root
    gate_off
    return_tokens || die "The gate still holds the Microsoft sign-in and is stopped, so Outlook mail is off. Check that the disk is not full and that the auth directory is yours (deploy/enable-mail-mediation.sh), then run --rollback again. To start the gate again instead, run --update."
    rm -f "$MARKER"
    gate_remove
    restart_clients
    grn "The Microsoft sign-in is the owner's again; the gate is off."
    say "The user $GATE_USER, $GATE_TREE and $GATE_LOG_DIR stay; remove them by hand if you want."
}

# A Mac's own forms take the place of the ones above.
[ "$(uname -s)" != Darwin ] || . "$SRC/deploy/macos/graph-gate.sh"

AUDIT_AFTER=""
case "${1:-}" in
    "")          # A second run repairs the install and keeps its mode.
                 AUDIT_AFTER=1
                 if [ -e "$MARKER" ]; then enable "$(sed -n 's/^EA_GATE_MODE=//p' "$GATE_ENV" | grep -x -E 'observe|enforce' || echo observe)"
                 else enable observe; fi ;;
    --enforce)   AUDIT_AFTER=1
                 if [ -e "$MARKER" ]; then set_mode enforce; else enable enforce; fi ;;
    --observe)   AUDIT_AFTER=1
                 if [ -e "$MARKER" ]; then set_mode observe; else enable observe; fi ;;
    --update)    AUDIT_AFTER=1; update "${2:-}" ;;
    --sign-in)   AUDIT_AFTER=1; sign_in ;;
    --chat-sign-in) chat_sign_in "${2:-}" ;;
    --passkey)   passkey_add ;;
    --passkey-remove) passkey_remove "${2:-}" ;;
    --pass-hours) pass_hours "${2:-}" ;;
    --status)    status ;;
    --rollback)  AUDIT_AFTER=1; rollback ;;
    *)           sed -n '2,/^set -uo/{/^#/p;}' "$0"; exit 2 ;;
esac
rc=$?
[ "$rc" != 0 ] || [ -z "$AUDIT_AFTER" ] || audit_refresh "$REAL_USER" "$SRC"
exit "$rc"
