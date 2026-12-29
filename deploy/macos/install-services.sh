#!/bin/bash
# install-services.sh: the owner-side services on macOS, hardened from the start.
#
# The macOS counterpart of the systemd units plus deploy/harden-permissions.sh
# (docs/SETUP.md "Services" and "Hardening"). Installs two root LaunchDaemons that run as the
# owner, never as ea-bot:
#
#   <prefix>.ea-chat-bot        /opt/ea-system/ea-chat-bot.py
#   <prefix>.ea-mail-mediator   /opt/ea-system/preprocessor/mail_mediator.py
#
# <prefix> is org.ea-system on a new install; an install deployed under the
# legacy prefix keeps that one.
#
# With an update channel on (docs/updates.md), /opt/ea-system becomes the
# updater's release layout (scripts/update.py layout) and a third
# LaunchDaemon, <prefix>.tacitus-update, runs the updater as the owner every
# hour. Without one, the tree stays the plain directory deploy.sh keeps.
#
# Same guarantees as the hardened Linux units: code from /opt/ea-system (an
# owner-owned export of the owner's repo under root-owned /opt, not ea-bot's
# clone), the interpreter from the owner's private home, and environment only
# from owner-private files (~/.ea-private/bot.env, secrets.env), loaded by the
# root-owned launcher /usr/local/libexec/ea-service-run.sh. Every file here is
# root- or owner-owned; ea-bot can rewrite none of it.
#
# Run AFTER the chat platform is configured (docs/SETUP.md "Web chat" or "Slack"): step 3 below
# seeds ~/.ea-private/chat.json from ea-config.json's chat block only when the
# file is missing, so running earlier would freeze the template values.
# On a mode with no chat platform (reviewer) it installs the
# mediator alone; deploy/enable-mail-mediation.sh then turns mediation on.
#
#   sudo bash deploy/macos/install-services.sh            # install / re-install
#   sudo bash deploy/macos/install-services.sh --status
#   sudo bash deploy/macos/install-services.sh --remove   # leaves /opt and ~/.ea-private
#
# Step 3 cannot ask a question: it runs the seed two sudo hops down, where a
# typed answer never arrives. A value the seed must confirm (a new owner-
# trusted key on an upgrade, or a first seed) comes in as a flag, passed
# through to `owner_trust.py seed`:
#
#   sudo bash deploy/macos/install-services.sh --calendar-account <addr> --profile-name "<name>"
#
# or the owner runs the seed at a terminal first (python3
# preprocessor/owner_trust.py seed) and then the installer. The one root step
# (deploy/apply-host.sh) passes --confirmed FILE: the values its one screen
# confirmed, which the seed takes in place of the flags.
#
# Design and troubleshooting: docs/macos-services.md
set -euo pipefail

[ "$(uname -s)" = Darwin ] || { echo "ERROR: macOS only; on Linux use deploy/harden-permissions.sh." >&2; exit 1; }
[ "$(id -u)" = 0 ] || { echo "ERROR: run with sudo." >&2; exit 1; }
OWNER="${SUDO_USER:-}"
[ -n "$OWNER" ] && [ "$OWNER" != root ] || { echo "ERROR: run with sudo from the owner account." >&2; exit 1; }

OWNER_UID="$(id -u "$OWNER")"
OWNER_GROUP="$(id -gn "$OWNER")"
OWNER_HOME="$(dscl . -read "/Users/$OWNER" NFSHomeDirectory | awk '{print $2}')"
EABOT_HOME="$(dscl . -read /Users/ea-bot NFSHomeDirectory 2>/dev/null | awk '{print $2}' || true)"
[ -n "$EABOT_HOME" ] || { echo "ERROR: no ea-bot user; run scripts/install/setup-ea-user-macos.sh first." >&2; exit 1; }
REPO_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
LIVE=/opt/ea-system
# The script takes the repository from its own location, so run from the
# deployed copy it would take $LIVE: a plain export with no .git and no
# venv. Refuse that before anything is touched (2026-11-09: run from
# $LIVE it picked a bare Homebrew python3 and failed at step 1, after the
# chat check had already run on that interpreter).
if [ ! -e "$REPO_DIR/.git" ]; then
    echo "ERROR: $REPO_DIR is not a git checkout (no .git); this is the deployed copy, not the owner's repository." >&2
    echo "       Run the script from the checkout: sudo bash <checkout>/deploy/macos/install-services.sh" >&2
    exit 1
fi
EA_TREE="$EABOT_HOME/.ea"
PRIV="$OWNER_HOME/.ea-private"
BOT_ENV="$PRIV/bot.env"
SECRETS="$PRIV/secrets.env"
# The interpreter: the checkout's venv, else the python3 install.sh chose
# (its shim), else Homebrew's. Apple's /usr/bin/python3 is too old.
VENV_PY=""
for _py in "$REPO_DIR/.venv/bin/python3" "$OWNER_HOME/.local/share/ea-system/bin/python3" \
           /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    if [ -x "$_py" ]; then VENV_PY="$_py"; break; fi
done
[ -n "$VENV_PY" ] || { echo "ERROR: no python3 3.10+ for the services; run ./install.sh first." >&2; exit 1; }
# The services import the packages of requirements.txt; a python3 that
# lacks them (a bare Homebrew install) would pass every step and fail at
# the first import. Probe one such package before anything is touched.
if ! "$VENV_PY" -I -c 'import requests' 2>/dev/null; then
    echo "ERROR: $VENV_PY has no 'requests': not an interpreter with requirements.txt installed." >&2
    echo "       The services run on the checkout's venv (docs/macos-services.md): python3.14 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
    exit 1
fi
LAUNCHER=/usr/local/libexec/ea-service-run.sh
# The mediator's sandbox (deploy/macos/mediator-sandbox.sh): its profile, the
# PDF reader's wrapper that is its one door out, and that wrapper's profile.
MED_PROFILE=/usr/local/libexec/ea-mail-mediator.sb
PDF_WRAPPER=/usr/local/libexec/ea-pdf-read
PDF_PROFILE=/usr/local/libexec/ea-pdf-child.sb
RELOAD="$REPO_DIR/deploy/macos/launchd-reload.sh"   # bootout, wait, bootstrap
SUDOERS=/etc/sudoers.d/ea-services
# launchd labels: a new install uses the neutral prefix; an install
# deployed under the legacy prefix keeps it (preprocessor/launchd_labels.py).
LABEL_PREFIX=org.ea-system
for _n in ea-chat-bot ea-mail-mediator; do
    if [ -f "/Library/LaunchDaemons/edu.colorado.$_n.plist" ]; then LABEL_PREFIX=edu.colorado; fi  # legacy-launchd-label
done
BOT=$LABEL_PREFIX.ea-chat-bot
MED=$LABEL_PREFIX.ea-mail-mediator
UPD=$LABEL_PREFIX.tacitus-update
GW=$LABEL_PREFIX.ea-tool-gateway   # optional: deploy/macos/tool-gateway.sh writes it

plist_of() { echo "/Library/LaunchDaemons/$1.plist"; }
log_of()   { echo "$PRIV/logs/$1.launchd.log"; }

job_line() {   # one line of state for a job
    local out pid state code
    out="$(launchctl print "system/$1" 2>/dev/null)" || { echo "not loaded"; return; }
    state="$(awk -F' = ' '/^\tstate = /{print $2; exit}' <<<"$out")"
    pid="$(awk -F' = ' '/^\tpid = /{print $2; exit}' <<<"$out")"
    code="$(awk -F' = ' '/last exit code = /{print $2; exit}' <<<"$out")"
    echo "state=${state:-?} pid=${pid:--} last_exit=${code:--}"
}

status() {
    echo "== jobs"
    for j in "$BOT" "$MED" "$UPD" "$GW"; do printf '  %-32s %s\n' "$j" "$(job_line "$j")"; done
    echo "== code"
    echo "  live:  $(cat "$LIVE/.version" 2>/dev/null || true) $(cat "$LIVE/.deployed-commit" 2>/dev/null || echo none)  ($LIVE)"
    echo "  repo:  $(sudo -u "$OWNER" git -C "$REPO_DIR" rev-parse --short HEAD 2>/dev/null || echo ?)  ($REPO_DIR)"
    echo "== files"
    ls -l "$LAUNCHER" "$MED_PROFILE" "$PDF_WRAPPER" "$PDF_PROFILE" "$(plist_of "$BOT")" "$(plist_of "$MED")" \
        "$(plist_of "$UPD")" "$SUDOERS" 2>&1 | sed 's/^/  /'
    ls -l "$BOT_ENV" "$SECRETS" "$PRIV/chat.json" 2>&1 | sed 's/^/  /'
}

# Flags for the seed (step 3), passed through as given; see the header.
SEED_ARGS=()
while [ $# -gt 0 ]; do
    case "$1" in
        --status|--remove) break ;;
        --calendar-account|--calendar-id|--profile-name|--chat-*|--confirmed)
            [ $# -ge 2 ] || { echo "ERROR: $1 needs a value." >&2; exit 2; }
            SEED_ARGS+=("$1" "$2"); shift 2 ;;
        *) echo "ERROR: unknown option $1 (see the header of $0)." >&2; exit 2 ;;
    esac
done
if [ "${1:-}" = --status ]; then status; exit 0; fi
if [ "${1:-}" = --remove ]; then
    for j in "$BOT" "$MED" "$UPD" "$GW"; do
        launchctl bootout "system/$j" 2>/dev/null || true
        rm -f "$(plist_of "$j")"
    done
    rm -f "$LAUNCHER" "$MED_PROFILE" "$PDF_WRAPPER" "$PDF_PROFILE" "$SUDOERS"
    echo "Removed the LaunchDaemons, the launcher, the mediator's sandbox and $SUDOERS."
    echo "Left in place: $LIVE and $PRIV (bot.env, secrets.env, chat.json)."
    exit 0
fi

for p in "$VENV_PY" "$EABOT_HOME/ea-system/ea-chat-bot.py" \
         "$REPO_DIR/preprocessor/owner_trust.py" "$REPO_DIR/preprocessor/resident_python.py" \
         "$REPO_DIR/deploy/macos/ea-service-run.sh" \
         "$REPO_DIR/deploy/macos/mediator-sandbox.sh" "$RELOAD"; do
    [ -e "$p" ] || { echo "ERROR: missing expected path: $p" >&2; exit 1; }
done
[ -d "$PRIV" ] && [ ! -L "$PRIV" ] && [ "$(stat -f %u "$PRIV")" = "$OWNER_UID" ] \
    && [ "$(stat -f %Lp "$PRIV")" = 700 ] \
    || { echo "ERROR: $PRIV must be a 0700 directory owned by $OWNER." >&2; exit 1; }
echo "[services] owner=$OWNER  interpreter=$VENV_PY  live=$LIVE  private=$PRIV"

# Owner-side steps run as the owner with a clean environment, as
# harden-permissions.sh does with runuser.
as_owner() {
    sudo -u "$OWNER" env -i HOME="$OWNER_HOME" PATH=/usr/bin:/bin \
        EA_DIR="$EA_TREE" EA_PRIVATE_DIR="$PRIV" "$@"
}

# The services' PATH. The bot hands it to the assistant's tool calls, so the
# folder of the python3 setup filled comes before the standard folders,
# where another python3 can be first. The helper names one that ea-bot can
# enter and cannot change, never one in the owner's home, else nothing.
PY_DIR="$(as_owner "$VENV_PY" -I "$REPO_DIR/preprocessor/resident_python.py" 2>/dev/null || true)"
PATH_LIST="$REPO_DIR/.venv/bin:${PY_DIR:+$PY_DIR:}/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
if [ -n "$PY_DIR" ]; then
    echo "[services] the assistant's tool calls run $PY_DIR/python3"
else
    echo "[services] found no Python outside your home that holds the packages and that the assistant can start; the services' PATH names the system folders only"
fi

# The jobs this profile runs: the mediator always, the bot only with a
# chat platform. A bot job left from an earlier profile is removed.
# `feature chat` exits 1 for "off" and says nothing; a check that could
# not run (a traceback, a sudo refusal) is not "off", and must not cost
# the bot its job.
JOBS="$MED"
if chat_err="$(as_owner "$VENV_PY" "$REPO_DIR/preprocessor/ea_config.py" feature chat 2>&1 >/dev/null)"; then
    JOBS="$MED $BOT"
    echo "[services] the profile has a chat platform: the bot and the mediator"
elif [ -n "$chat_err" ]; then
    echo "ERROR: the chat check (ea_config.py feature chat) failed, so nothing was changed:" >&2
    printf '%s\n' "$chat_err" | sed 's/^/       /' >&2
    exit 1
else
    echo "[services] no chat platform on this profile: the mediator only, no bot job"
    launchctl bootout "system/$BOT" 2>/dev/null || true
    rm -f "$(plist_of "$BOT")"
fi

echo "[services] 1/7  owner-owned code tree at $LIVE (git archive of $REPO_DIR HEAD)"
# export_head DIR: the owner's HEAD into DIR (an empty directory). The cat
# takes what a Mac's tar leaves unread at the end, which would end git with
# an error.
export_head() {
    ( set -o pipefail
      sudo -u "$OWNER" git -C "$REPO_DIR" -c tar.umask=022 archive --format=tar HEAD \
          | { tar -x -C "$1" -f - && cat >/dev/null; } )
}
# The update channel decides the tree's shape (docs/updates.md), as in
# deploy/harden-permissions.sh.
CHANNEL="$(as_owner "$VENV_PY" "$REPO_DIR/scripts/update.py" --live "$LIVE" channel 2>/dev/null || echo off)"
UPDATER=0
if [ -L "$LIVE" ]; then
    echo "  $LIVE is the updater's release layout (channel $CHANNEL); its code is the updater's to change"
    "$VENV_PY" -I "$REPO_DIR/scripts/update.py" --live "$LIVE" layout --owner "$OWNER"
    UPDATER=1
elif [ "$CHANNEL" = latest ] || [ "$CHANNEL" = stable ]; then
    echo "  update channel $CHANNEL: $LIVE becomes the updater's release layout (docs/updates.md)"
    if [ -d "$LIVE" ]; then
        "$VENV_PY" -I "$REPO_DIR/scripts/update.py" --live "$LIVE" layout --owner "$OWNER"
    else
        SEED="$(mktemp -d)"
        chmod 755 "$SEED"
        export_head "$SEED" || { rm -rf "$SEED"; echo "ERROR: git archive failed; $LIVE unchanged" >&2; exit 1; }
        sudo -u "$OWNER" git -C "$REPO_DIR" rev-parse --short HEAD > "$SEED/.deployed-commit"
        sudo -u "$OWNER" git -C "$REPO_DIR" describe --tags --exact-match --match 'v[0-9]*' HEAD \
            > "$SEED/.version" 2>/dev/null || rm -f "$SEED/.version"
        "$VENV_PY" -I "$REPO_DIR/scripts/update.py" --live "$LIVE" layout --owner "$OWNER" --seed "$SEED" \
            || { rm -rf "$SEED"; echo "ERROR: the release layout failed; $LIVE unchanged" >&2; exit 1; }
        rm -rf "$SEED"
    fi
    UPDATER=1
else
    install -d -o "$OWNER" -g ea -m 750 "$LIVE"
    EXPORT="$(mktemp -d)"
    chmod 755 "$EXPORT"
    export_head "$EXPORT" || { rm -rf "$EXPORT"; echo "ERROR: git archive failed; $LIVE unchanged" >&2; exit 1; }
    rsync -a --delete --exclude .git "$EXPORT/" "$LIVE/"
    rm -rf "$EXPORT"
    sudo -u "$OWNER" git -C "$REPO_DIR" rev-parse --short HEAD > "$LIVE/.deployed-commit"
    chown -R "$OWNER:ea" "$LIVE"
    chmod 750 "$LIVE"
fi

echo "[services] 2/7  owner-owned bot environment ($BOT_ENV)"
MODEL_LINE="$(grep -E '^EA_MODEL=' "$EA_TREE/.env" 2>/dev/null || true)"
{ echo "# EA bot process environment (owner-owned; not writable by ea-bot)."
  echo "CLAUDE_BIN=$EABOT_HOME/.local/bin/claude"
  [ -n "$MODEL_LINE" ] && echo "$MODEL_LINE"; } > "$BOT_ENV.tmp"
chown "$OWNER:$OWNER_GROUP" "$BOT_ENV.tmp"; chmod 600 "$BOT_ENV.tmp"
mv -f "$BOT_ENV.tmp" "$BOT_ENV"

echo "[services] 3/7  owner-private secrets and chat settings (seeded only when missing)"
# stdin is /dev/null: the seed never prompts here (a prompt two sudo hops
# down is never answered); a value it must confirm comes from SEED_ARGS.
if ! as_owner "$VENV_PY" "$REPO_DIR/preprocessor/owner_trust.py" seed --ea-dir "$EA_TREE" \
        ${SEED_ARGS[@]+"${SEED_ARGS[@]}"} </dev/null; then
    cat >&2 <<EOF
ERROR: the owner-private seed stopped: a value it must confirm was not given (see above).
       This step cannot ask for it. Either run again with the value as a flag, for example
         sudo bash $0 --calendar-account <addr> --profile-name "<name>"
       or confirm it at a terminal as $OWNER, then run this installer again:
         $VENV_PY $REPO_DIR/preprocessor/owner_trust.py seed --ea-dir $EA_TREE
       Nothing after step 2 was changed.
EOF
    exit 1
fi

echo "[services] 4/7  harvested token file modes"
as_owner "$VENV_PY" "$REPO_DIR/preprocessor/owner_trust.py" token-modes --ea-dir "$EA_TREE" \
    || echo "[services] WARNING: could not set the mode of a token file (see above)" >&2

echo "[services] 5/7  root-owned launcher ($LAUNCHER) and the mediator's sandbox ($MED_PROFILE)"
install -d -o root -g wheel -m 755 /usr/local/libexec
install -o root -g wheel -m 755 "$REPO_DIR/deploy/macos/ea-service-run.sh" "$LAUNCHER"
# The mediator writes only to the roots its Linux unit writes to, plus the
# owner's own temporary and cache folders, which macOS keeps per user.
. "$REPO_DIR/deploy/macos/mediator-sandbox.sh"
real_dir() { [ -n "$1" ] && ( cd "$1" 2>/dev/null && pwd -P ); }
OWNER_TMP="$(real_dir "$(sudo -u "$OWNER" getconf DARWIN_USER_TEMP_DIR 2>/dev/null)")" || OWNER_TMP=""
OWNER_CACHE="$(real_dir "$(sudo -u "$OWNER" getconf DARWIN_USER_CACHE_DIR 2>/dev/null)")" || OWNER_CACHE=""
install -d -o "$OWNER" -g "$OWNER_GROUP" -m 700 "$OWNER_HOME/.ea-mediator-staging"
write_root_file() {   # $1 path, $2 mode; the text on stdin
    cat > "$1.tmp" && chown root:wheel "$1.tmp" && chmod "$2" "$1.tmp" && mv -f "$1.tmp" "$1"
}
mediator_sandbox_profile "$OWNER_HOME" "$(cd "$EABOT_HOME" && pwd -P)" "$OWNER_TMP" "$OWNER_CACHE" \
    | write_root_file "$MED_PROFILE" 644
# The PDF reader's profile for the services' interpreter and the live tree,
# as preprocessor/pdf_child.py builds it, and its wrapper.
PDF_SBPL="$(as_owner "$VENV_PY" -I "$LIVE/preprocessor/pdf_child.py" --profile)" \
    && [ -n "$PDF_SBPL" ] || { echo "ERROR: could not build the PDF reader's profile (pdf_child.py --profile)" >&2; exit 1; }
printf '%s\n' "$PDF_SBPL" | write_root_file "$PDF_PROFILE" 644
pdf_read_wrapper "$VENV_PY" "$LIVE" "$PDF_PROFILE" | write_root_file "$PDF_WRAPPER" 755

echo "[services] 6/7  LaunchDaemons and the restart grant"
write_plist() {   # $1 label, $2 program (under $LIVE), $3 extra env XML, $4 throttle, $5 launcher XML
    local plist log
    plist="$(plist_of "$1")"; log="$(log_of "$1")"
    install -d -o "$OWNER" -g "$OWNER_GROUP" -m 700 "$PRIV/logs"
    [ -e "$log" ] || install -o "$OWNER" -g "$OWNER_GROUP" -m 600 /dev/null "$log"
    cat > "$plist.tmp" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- Written by deploy/macos/install-services.sh. Do not edit; re-run it. -->
<plist version="1.0">
<dict>
    <key>Label</key><string>$1</string>
    <key>UserName</key><string>$OWNER</string>
    <key>InitGroups</key><true/>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>$LAUNCHER</string>
        <string>--env</string><string>$BOT_ENV</string>
        <string>--env</string><string>$SECRETS</string>${5:-}
        <string>--</string>
        <string>$VENV_PY</string>
        <string>$LIVE/$2</string>
    </array>
    <key>WorkingDirectory</key><string>$LIVE</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>HOME</key><string>$OWNER_HOME</string>
        <key>PATH</key><string>$PATH_LIST</string>
        <key>PYTHONUNBUFFERED</key><string>1</string>$3
    </dict>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><true/>
    <key>ThrottleInterval</key><integer>$4</integer>
    <key>StandardOutPath</key><string>$log</string>
    <key>StandardErrorPath</key><string>$log</string>
</dict>
</plist>
EOF
    plutil -lint "$plist.tmp" >/dev/null
    chown root:wheel "$plist.tmp"; chmod 644 "$plist.tmp"
    mv -f "$plist.tmp" "$plist"
}
case " $JOBS " in *" $BOT "*) write_plist "$BOT" ea-chat-bot.py "" 10 ;; esac
write_plist "$MED" preprocessor/mail_mediator.py "
        <key>EA_DIR</key><string>$EA_TREE</string>" 5 "
        <string>--sandbox</string><string>$MED_PROFILE</string>"

# The updater: hourly, as the owner, with its own wait of up to 15 minutes
# first (launchd has no randomized delay). Not KeepAlive: each run ends.
if [ "$UPDATER" = 1 ]; then
    install -d -o "$OWNER" -g "$OWNER_GROUP" -m 700 "$PRIV/logs"
    [ -e "$PRIV/logs/update.log" ] || install -o "$OWNER" -g "$OWNER_GROUP" -m 600 /dev/null "$PRIV/logs/update.log"
    cat > "$(plist_of "$UPD").tmp" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- Written by deploy/macos/install-services.sh. Do not edit; re-run it. -->
<plist version="1.0">
<dict>
    <key>Label</key><string>$UPD</string>
    <key>UserName</key><string>$OWNER</string>
    <key>InitGroups</key><true/>
    <key>ProgramArguments</key>
    <array>
        <string>$VENV_PY</string>
        <string>$LIVE/scripts/update.py</string>
        <string>run</string>
        <string>--jitter</string><string>900</string>
    </array>
    <key>WorkingDirectory</key><string>$OWNER_HOME</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>HOME</key><string>$OWNER_HOME</string>
        <key>PATH</key><string>$PATH_LIST</string>
        <key>PYTHONUNBUFFERED</key><string>1</string>
    </dict>
    <key>StartInterval</key><integer>3600</integer>
    <key>RunAtLoad</key><false/>
    <key>StandardOutPath</key><string>$PRIV/logs/update.log</string>
    <key>StandardErrorPath</key><string>$PRIV/logs/update.log</string>
</dict>
</plist>
PLIST
    plutil -lint "$(plist_of "$UPD").tmp" >/dev/null
    chown root:wheel "$(plist_of "$UPD").tmp"; chmod 644 "$(plist_of "$UPD").tmp"
    mv -f "$(plist_of "$UPD").tmp" "$(plist_of "$UPD")"
    "$RELOAD" "$UPD" "$(plist_of "$UPD")" || exit 1
    echo "  $UPD: hourly; output in $PRIV/logs/update.log"
else
    launchctl bootout "system/$UPD" 2>/dev/null || true
    rm -f "$(plist_of "$UPD")"
fi

# The post-commit deploy restarts the two jobs; these exact commands only.
# The mediator's sandbox reaches the PDF reader's own sandbox through its
# wrapper, run as the owner (deploy/macos/mediator-sandbox.sh).
cat > "$SUDOERS.tmp" <<EOF
# Written by deploy/macos/install-services.sh: the deploy hook restarts the
# EA services after it syncs $LIVE (these two commands only), and an owner
# process in the mail mediator's sandbox starts the PDF reader's child
# through its root-owned wrapper.
$OWNER ALL=(root) NOPASSWD: /bin/launchctl kickstart -k system/$BOT, /bin/launchctl kickstart -k system/$MED
$OWNER ALL=($OWNER) NOPASSWD: $PDF_WRAPPER
EOF
chmod 440 "$SUDOERS.tmp"
visudo -cf "$SUDOERS.tmp" >/dev/null || { rm -f "$SUDOERS.tmp"; echo "ERROR: sudoers syntax check failed" >&2; exit 1; }
mv -f "$SUDOERS.tmp" "$SUDOERS"

echo "[services] 7/7  load and verify"
# Each job is unloaded, then loaded again once launchd has forgotten it:
# a bootstrap while the old instance is still draining (the bot takes up
# to 80 s) fails with "Bootstrap failed: 5: Input/output error" and would
# leave the job unloaded (2026-11-09). A job the helper cannot load is
# reported and the other jobs are still loaded; the script exits 1 below.
ok=1
MED_FAILED=""
for j in $JOBS; do
    "$RELOAD" "$j" "$(plist_of "$j")" || ok=0
done
# A job's pid, once it has one and keeps it: KeepAlive restarts a job that
# crashes at start, so a pid seen once can be a crash loop. The same pid
# five seconds apart is a job that runs. Prints nothing for a job that
# does not run.
steady_pid() {
    local pid="" again
    for _ in $(seq 1 30); do
        pid="$(launchctl print "system/$1" 2>/dev/null | awk -F' = ' '/^\tpid = / && !n++ {print $2}')"
        [ -n "$pid" ] && break
        sleep 2
    done
    [ -n "$pid" ] || return 1
    sleep 5
    again="$(launchctl print "system/$1" 2>/dev/null | awk -F' = ' '/^\tpid = / && !n++ {print $2}')"
    [ "$again" = "$pid" ] || { echo "    $1 restarted (pid $pid, then ${again:-none}): it crashes at start" >&2; return 1; }
    echo "$pid"
}
for j in $JOBS; do
    if ! pid="$(steady_pid "$j")"; then
        printf '  %-32s NOT RUNNING  %s\n' "$j" "$(job_line "$j")"; ok=0
        tail -5 "$(log_of "$j")" 2>/dev/null | sed 's/^/    /'
        [ "$j" = "$MED" ] && MED_FAILED="it does not keep running"
        continue
    fi
    user="$(ps -o user= -p "$pid" | tr -d ' ')"
    cmd="$(ps -o command= -p "$pid")"
    printf '  %-32s running pid=%s user=%s\n' "$j" "$pid" "$user"
    [ "$user" = "$OWNER" ] || { echo "    runs as $user, not $OWNER" >&2; ok=0; }
    case "$cmd" in *"$LIVE/"*) ;; *) echo "    not running from $LIVE: $cmd" >&2; ok=0 ;; esac
    case "$cmd" in *"$EABOT_HOME/"*) echo "    command line names ea-bot space: $cmd" >&2; ok=0 ;; esac
done

# The mediator in its sandbox must still answer: one harmless request
# through its queue, as ea-bot (preprocessor/mediator_ping.py). When it does
# not keep running or does not answer, the mediator goes back to the
# launcher without the sandbox, and this step fails and says so.
if [ -z "${MED_FAILED:-}" ]; then
    if ! ping_line="$(as_owner "$VENV_PY" -I "$LIVE/preprocessor/mediator_ping.py" --timeout 20 2>&1)"; then
        MED_FAILED="${ping_line:-it did not answer a request}"
    else
        echo "  $MED: $ping_line, inside its sandbox"
    fi
fi
if [ -n "${MED_FAILED:-}" ]; then
    echo "[services] the mail mediator failed inside its sandbox: $MED_FAILED." >&2
    echo "[services] it runs again without the sandbox, as before; the doctor's hardening line says so." >&2
    write_plist "$MED" preprocessor/mail_mediator.py "
        <key>EA_DIR</key><string>$EA_TREE</string>" 5
    "$RELOAD" "$MED" "$(plist_of "$MED")" || true
    echo "[services] logs: $(log_of "$MED"). Report it with: $VENV_PY $REPO_DIR/scripts/ea-doctor.py --share" >&2
    ok=0
fi

if [ "$ok" = 1 ]; then
    echo "[services] done. The jobs ($JOBS) run as $OWNER from $LIVE with owner-private environment files only."
    echo "[services] next, mail mediation: sudo bash $REPO_DIR/deploy/enable-mail-mediation.sh"
    echo "[services] confirm the chat values printed in step 3; then run: $VENV_PY $REPO_DIR/scripts/ea-doctor.py"
    . "$REPO_DIR/deploy/audit-refresh.sh"
    audit_refresh "$OWNER" "$REPO_DIR"
else
    echo "[services] WARNING: a job is not running as expected. Logs: $PRIV/logs/*.launchd.log" >&2
    echo "[services] a job reported NOT loaded above: run the bootstrap command it printed, then --status" >&2
    exit 1
fi
