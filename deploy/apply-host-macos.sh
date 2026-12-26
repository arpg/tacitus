# apply-host-macos.sh: the install's own root steps on macOS, in order.
#
# Sourced by deploy/apply-host.sh on macOS in place of its Linux install
# steps, so the owner types the same one command on both systems:
#
#     sudo bash deploy/apply-host.sh            # from your checkout
#     sudo bash deploy/apply-host.sh --plan     # say what it would run, change nothing
#
# The contract is the Linux one. One screen shows every value the run uses
# first (preprocessor/owner_trust.py confirm, run as you): each value whose
# wrong copy would hand ea-bot a credential or a send path is typed back, and
# the rest take one yes. Nothing changes before that screen is confirmed.
# Then each step says what it does and why before it runs, and runs only
# when its check finds it missing, so a second run asks nothing and says
# "all done" in one line (--plan lists each step as done). The steps, each
# with its check:
#
#   service-account  dscl knows ea-bot, ~/.ea is a link into its home, its copy of the
#                    code is there (and its own Claude Code, with Claude picked), and
#                    sudo -n -u ea-bot works for you (scripts/install/setup-ea-user-macos.sh)
#   overlay          CLAUDE.local.md is in ea-bot's copy of the code (install_overlay.py)
#   bot-login        ea-bot's Claude settings hold its year-long token; ea-bot has no
#                    keychain (scripts/install/ea-bot-token.sh). Only with Claude picked
#                    (deploy/models.sh)
#   web-serve        tailscale serve lists the web chat, on a web chat install
#   services         /opt/ea-system is deployed and the LaunchDaemons are loaded: the
#                    mediator, in its sandbox, and the bot in a chat mode
#                    (deploy/macos/install-services.sh, the macOS form of the hardening)
#   trust            a value to trust is new since the services step (owner_trust.py seed)
#   mediation        mail_mediation.enabled is on and no kill file is set
#                    (deploy/enable-mail-mediation.sh)
#   cron             your crontab has lines pointed at /opt/ea-system, and the block's PATH
#                    names the Python setup filled (scripts/install/setup.sh --install-cron)
#
# macOS tools only: dscl for the accounts, launchctl for the services, no
# getent, no systemctl, no runuser. sudo on macOS gives the command a pseudo-
# terminal of its own, where a prompt is never answered (owner_trust.py
# _interactive), so your own steps run through a privilege drop in
# /usr/bin/python3 that keeps this terminal; ea-bot's steps, which ask
# nothing, run through sudo. Bash 3.2, the one macOS ships: no arrays and no
# bash 4 forms. It uses apply-host.sh's red, grn, bold, read_plan, plan_get,
# plan_is_confirmed, serve_args, serve_read, serve_ok, serve_line,
# config_tree, own_claude, models_want_claude, TOKEN_PROBE, REAL_USER, CODE
# and PLAN.

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  echo "This file is part of the one root step: run  sudo bash deploy/apply-host.sh" >&2
  exit 2
fi

mac_home_of(){ dscl . -read "/Users/$1" NFSHomeDirectory 2>/dev/null | awk '/^NFSHomeDirectory:/ {print $2; exit}'; }
mac_bot_exists(){ dscl . -read /Users/ea-bot >/dev/null 2>&1; }
mac_bot_home(){ local h; h="$(mac_home_of ea-bot)"; echo "${h:-/Users/ea-bot}"; }

# Where the code and the services go (sudo resets the environment, so only
# a test or a root shell sets these).
LIVE="${EA_LIVE_DIR:-/opt/ea-system}"
LAUNCHD="${EA_LAUNCHD_DIR:-/Library/LaunchDaemons}"
REAL_HOME="$(mac_home_of "$REAL_USER")"
EA_BOT_HOME="$(mac_bot_home)"
PRIV="$REAL_HOME/.ea-private"
CONFIRMED="$PRIV/apply-host-confirmed.json"
MAC_UNITS="service-account overlay bot-login web-serve services trust mediation cron"
# The python3 the steps use must be one the requirements support: 3.10 to
# 3.14 (install.sh refuses newer ones and installs python@3.12). Apple's
# /usr/bin/python3 is 3.9, and Homebrew's unversioned python3 can be newer
# than 3.14. So each loop takes the first candidate in that range: the
# versioned Homebrew ones first, then the unversioned ones.
BREW_PREFIXES="${EA_BREW_PREFIXES:-/opt/homebrew /usr/local}"
py_supported() {
  "$1" -I -c 'import sys; sys.exit(0 if (3, 10) <= sys.version_info[:2] <= (3, 14) else 1)' 2>/dev/null
}
# pick_py CANDIDATE...: the first supported one, else nothing.
pick_py() {
  for _py in "$@"; do
    if [ -x "$_py" ] && py_supported "$_py"; then printf '%s' "$_py"; return 0; fi
  done
  return 1
}
brew_pythons() {
  for _v in 3.13 3.12 3.14 3.11 3.10; do
    for _p in $BREW_PREFIXES; do echo "$_p/opt/python@$_v/libexec/bin/python3"; done
  done
  for _p in $BREW_PREFIXES; do echo "$_p/bin/python3"; done
}
# The python3 your own processes use: the one install.sh chose, else a
# supported Homebrew one. With none supported it stays the first python3
# found, and the check in mac_install_steps, where setup's code first runs,
# says what to install.
OWNER_PY="$(pick_py "$REAL_HOME/.local/share/ea-system/bin/python3" $(brew_pythons))" || OWNER_PY=""
if [ -z "$OWNER_PY" ]; then
  for _py in "$REAL_HOME/.local/share/ea-system/bin/python3" $(brew_pythons) /usr/bin/python3; do
    if [ -x "$_py" ]; then OWNER_PY="$_py"; break; fi
  done
fi
OWNER_PATH="$REAL_HOME/.local/share/ea-system/bin:$REAL_HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
# ea-bot's interpreter for its two small steps (the overlay render, the
# token check), from a system directory ea-bot cannot write. install.sh's
# shim sits in your home, which ea-bot cannot read, so it is not tried here.
BOT_PY="$(pick_py $(brew_pythons))" || BOT_PY=/usr/bin/python3
# The privilege drop for your steps: root's own python3 (any version runs
# it), else yours.
DROP_PY=/usr/bin/python3
[ -x "$DROP_PY" ] || DROP_PY="$OWNER_PY"
if [ -n "$OWNER_PY" ]; then
  PRODUCT="$("$OWNER_PY" -I "$CODE/scripts/install/product_name.py" 2>/dev/null)" || PRODUCT=""
  [ -n "$PRODUCT" ] || PRODUCT=Tacitus
fi

# mac_as USER CMD...: CMD as USER, in this process group and on this
# terminal: the groups, the gid, then the uid, then exec. Already that user
# (a test), it only execs.
MAC_DROP='import os, pwd, sys
u = pwd.getpwnam(sys.argv[1])
if os.getuid() != u.pw_uid:
    os.initgroups(u.pw_name, u.pw_gid)
    os.setgid(u.pw_gid)
    os.setuid(u.pw_uid)
    if os.getuid() != u.pw_uid or os.geteuid() != u.pw_uid:
        sys.exit("the privilege drop to %s did not hold" % u.pw_name)
os.execvp(sys.argv[2], sys.argv[2:])'
mac_as(){ local user="$1"; shift; "$DROP_PY" -I -c "$MAC_DROP" "$user" "$@"; }

# Your steps run as you, never as root: they read files in ea-bot's space,
# and your ownership checks decide what is taken from there.
as_owner(){
  mac_as "$REAL_USER" /usr/bin/env -i HOME="$REAL_HOME" USER="$REAL_USER" LOGNAME="$REAL_USER" \
    PATH="$OWNER_PATH" TERM="${TERM:-dumb}" EA_DIR="$EA_BOT_HOME/.ea" EA_PRIVATE_DIR="$PRIV" \
    EA_BOT_HOME="$EA_BOT_HOME" "$@"
}
# From /: ea-bot cannot enter your checkout, and a command started there
# fails on getcwd.
as_bot(){ ( cd / && sudo -u ea-bot env -i HOME="$EA_BOT_HOME" PATH=/usr/bin:/bin EA_DIR="$EA_BOT_HOME/.ea" "$@" ); }

# The label of an installed LaunchDaemon by its last part (ea-mail-mediator,
# ea-chat-bot), whatever prefix the install has.
mac_label(){
  local p
  for p in "$LAUNCHD"/*."$1".plist; do
    if [ -f "$p" ]; then basename "$p" .plist; return 0; fi
  done
  return 1
}
mac_loaded(){ local l; l="$(mac_label "$1")" && launchctl print "system/$l" >/dev/null 2>&1; }
# The sandbox profile the mediator's LaunchDaemon names is the one this
# checkout writes (deploy/macos/mediator-sandbox.sh).
mac_sandbox_current(){
  local plist prof bot
  plist="$LAUNCHD/$(mac_label ea-mail-mediator).plist"
  prof="$(sed -n 's|.*<string>--sandbox</string><string>\([^<]*\)</string>.*|\1|p' "$plist" 2>/dev/null)"
  bot="$(cd "$EA_BOT_HOME" 2>/dev/null && pwd -P)" && [ -n "$prof" ] || return 1
  ( . "$CODE/deploy/macos/mediator-sandbox.sh" && mediator_sandbox_current "$prof" "$REAL_HOME" "$bot" )
}
# The services' PATH leads with the Python setup filled (resident_python.py),
# so that the assistant's tool calls find its packages. A service file from
# before that, or for another Python, is written again: the whole start of
# the list is compared, since the folder can be the first standard one,
# /usr/local/bin. With no answer there is nothing to compare. One question per run: it starts that Python as ea-bot.
MAC_PY_DIR=unasked
mac_path_current(){
  if [ "$MAC_PY_DIR" = unasked ]; then
    MAC_PY_DIR="$(as_owner "$OWNER_PY" -I "$CODE/preprocessor/resident_python.py" 2>/dev/null)" || MAC_PY_DIR=""
  fi
  [ -z "$MAC_PY_DIR" ] || grep -qF "/.venv/bin:$MAC_PY_DIR:/usr/local/bin:" "$LAUNCHD/$(mac_label ea-mail-mediator).plist" 2>/dev/null
}
mac_tailscale(){
  local t
  t="$(command -v tailscale 2>/dev/null)" && { echo "$t"; return 0; }
  for t in /Applications/Tailscale.app/Contents/MacOS/Tailscale /opt/homebrew/bin/tailscale /usr/local/bin/tailscale; do
    if [ -x "$t" ]; then echo "$t"; return 0; fi
  done
  return 1
}
MEDIATION_PROBE='import json, sys
try:
    d = json.load(open(sys.argv[1]))
except Exception:
    sys.exit(1)
m = d.get("mail_mediation") if isinstance(d, dict) else None
sys.exit(0 if isinstance(m, dict) and m.get("enabled") is True else 1)'

mac_title(){
  case "$1" in
    service-account) echo "the service account" ;;
    overlay)         echo "the install overlay" ;;
    bot-login)       echo "ea-bot's Claude login" ;;
    web-serve)       echo "the web chat on your tailnet" ;;
    services)        echo "the hardened services" ;;
    trust)           echo "your private settings" ;;
    mediation)       echo "mail mediation" ;;
    cron)            echo "the cron lines" ;;
  esac
}
mac_what(){
  case "$1" in
    service-account) echo "creates the hidden user ea-bot that $PRODUCT runs as (dscl), moves ~/.ea into its home, $(own_claude)writes the sudoers rule that lets you act as it (scripts/install/setup-ea-user-macos.sh)" ;;
    overlay)         echo "writes your institution's facts into the install overlay, the file every $PRODUCT session reads (install_overlay.py render, then install)" ;;
    bot-login)       echo "signs ea-bot in to Claude with a token that lasts about a year, kept in ea-bot's settings since ea-bot has no keychain: open the link it prints, approve, paste the code back, then paste the token it shows (scripts/install/ea-bot-token.sh)" ;;
    web-serve)       echo "publishes the web chat on your tailnet only: tailscale serve $(serve_args)" ;;
    services)        echo "copies the code to $LIVE, which ea-bot cannot change, writes your private settings from the values you confirmed, and writes and loads the LaunchDaemons that run as you: the mail mediator, and the chat bot in a chat mode (deploy/macos/install-services.sh)" ;;
    trust)           echo "copies the values you confirmed into your private folder, where your own processes read them (owner_trust.py seed)" ;;
    mediation)       echo "turns mail mediation on and makes the mail tokens yours alone (deploy/enable-mail-mediation.sh)" ;;
    cron)            echo "installs your cron lines, pointed at $LIVE (scripts/install/setup.sh --install-cron)" ;;
  esac
}
mac_why(){
  case "$1" in
    service-account) echo "a message that tricks $PRODUCT then cannot reach your files, your tokens or your Send button" ;;
    overlay)         echo "each session then knows your institution's mail domains and meeting link" ;;
    bot-login)       echo "$PRODUCT works through a Claude login of its own, kept apart from yours" ;;
    web-serve)       echo "your phone reaches the chat at this address, and only devices on your tailnet can" ;;
    services)        echo "a tricked $PRODUCT then cannot change what runs as you" ;;
    trust)           echo "your processes then trust only the values you confirmed, never ea-bot's copy" ;;
    mediation)       echo "$PRODUCT then reads and drafts mail only through your mediator, and cannot send mail or read a token" ;;
    cron)            echo "the briefings and the ledger upkeep then run on their own schedule" ;;
  esac
}
# 0 when the step applies to this install.
mac_applies(){
  case "$1" in
    bot-login) models_want_claude "$REAL_HOME" ;;
    web-serve) [ "$(plan_get web)" = 1 ] ;;
    # After a first install the services step has seeded; a value new since
    # then (the EA-Managed calendar named later) is seeded on its own.
    trust) mac_done services && [ "$(plan_get must)" != 0 ] && [ -n "$PLAN_JSON" ] ;;
    *) return 0 ;;
  esac
}
# 0 when the step's check finds it done.
mac_done(){
  case "$1" in
    service-account)
      mac_bot_exists && [ -L "$REAL_HOME/.ea" ] && [ -e "$EA_BOT_HOME/ea-system/CLAUDE.md" ] \
        && { ! models_want_claude "$REAL_HOME" || as_bot test -x "$EA_BOT_HOME/.local/bin/claude" 2>/dev/null; } \
        && ( cd / && mac_as "$REAL_USER" sudo -n -u ea-bot true ) >/dev/null 2>&1 ;;
    overlay) mac_bot_exists && [ -e "$EA_BOT_HOME/ea-system/CLAUDE.local.md" ] ;;
    bot-login)
      mac_bot_exists || return 1
      as_bot "$BOT_PY" -I -c "$TOKEN_PROBE" "$EA_BOT_HOME/.claude/settings.json" 2>/dev/null ;;
    # macOS has no socket of the chat's for tailscale serve (the standalone
    # app's extension cannot reach one), so the target here is loopback TCP;
    # a Unix socket route you made yourself still counts and is left alone.
    web-serve)
      local ts
      [ -n "$(plan_get port)" ] || return 1
      ts="$(mac_tailscale)" || return 1
      serve_read "$ts"
      serve_ok ;;
    # The mediator's LaunchDaemon names its sandbox (deploy/macos/
    # mediator-sandbox.sh): one written before the sandbox is written again,
    # and so is a sandbox profile that differs from the one this code writes.
    services)
      { [ -L "$LIVE" ] || [ -f "$LIVE/.deployed-commit" ]; } && mac_loaded ea-mail-mediator || return 1
      grep -q '<string>--sandbox</string>' "$LAUNCHD/$(mac_label ea-mail-mediator).plist" 2>/dev/null || return 1
      mac_sandbox_current || return 1
      mac_path_current || return 1
      case "$(plan_get profile)" in
        assistant|collaborator) mac_loaded ea-chat-bot ;;
        *) return 0 ;;
      esac ;;
    trust) read_plan; [ -n "$PLAN_JSON" ] && [ "$(plan_get must)" = 0 ] ;;
    mediation)
      mac_bot_exists && mac_label ea-mail-mediator >/dev/null \
        && [ ! -e "$EA_BOT_HOME/.ea/auth/mediation-disabled" ] \
        && as_bot "$BOT_PY" -I -c "$MEDIATION_PROBE" "$EA_BOT_HOME/.ea/config/ea-config.json" 2>/dev/null ;;
    # Lines pointed at $LIVE, and the PATH line setup.sh writes first in its
    # block: cron's own PATH finds Apple's python3 3.9, which runs none of
    # them, so a crontab from before that line is installed again. The line
    # also names, first or second, the folder the service files lead with:
    # the first can be in your home, which ea-bot cannot enter. setup.sh
    # reads that folder from the service file, so while the services are to
    # be written again the block is too.
    cron)
      local lead
      mac_path_current || return 1
      lead="$(as_owner "$OWNER_PY" -I "$CODE/preprocessor/resident_python.py" --installed 2>/dev/null)" || lead=""
      crontab -l -u "$REAL_USER" 2>/dev/null | awk -v live="$LIVE/" -v lead="$lead" '
            /^# >>> EA System setup.sh/ {
              getline nxt
              if (nxt ~ /^PATH=/) { split(substr(nxt, 6), d, ":"); path = (lead == "" || d[1] == lead || d[2] == lead) }
            }
            !/^[[:space:]]*#/ && index($0, live) { jobs = 1 }
            END { exit !(jobs && path) }' ;;
  esac
}
mac_run(){
  case "$1" in
    service-account)
      EA_APPLY_HOST=1 bash "$CODE/scripts/install/setup-ea-user-macos.sh" || return 1
      EA_BOT_HOME="$(mac_bot_home)" ;;
    overlay)
      as_bot "$BOT_PY" "$EA_BOT_HOME/ea-system/preprocessor/install_overlay.py" render \
        && as_owner "$OWNER_PY" "$CODE/preprocessor/install_overlay.py" install --tree "$EA_BOT_HOME/ea-system" ;;
    bot-login)
      if [ ! -t 0 ]; then
        red "  this step needs a terminal: run  bash $CODE/scripts/install/ea-bot-token.sh  in one"
        return 1
      fi
      bash "$CODE/scripts/install/ea-bot-token.sh" ;;
    web-serve)
      local ts
      if [ -z "$(plan_get port)" ]; then
        red "  the web chat has no address yet: answer setup's chat screen (this machine's tailnet name), then run this again"
        return 1
      fi
      if ! ts="$(mac_tailscale)"; then
        red "  Tailscale is not installed: install it and sign in on this Mac and your phone (docs/SETUP.md 'Web chat'), then run this again"
        return 1
      fi
      # A route that is there is never replaced, and a status that cannot be
      # read is not "no route".
      serve_read "$ts"
      case "$SERVE_STATE" in
        none) ;;
        unix|tcp|other) grn "  left as it is: $(serve_line)"; return 0 ;;
        *) red "  $(serve_line)"; red "  nothing was published or changed"; return 1 ;;
      esac
      "$ts" serve --bg --https="$(plan_get https)" --set-path "$(plan_get path)" \
        "http://127.0.0.1:$(plan_get port)$(plan_get path)" ;;
    services)
      if [ -f "$CONFIRMED" ]; then
        bash "$CODE/deploy/macos/install-services.sh" --confirmed "$CONFIRMED"
      else
        bash "$CODE/deploy/macos/install-services.sh"
      fi ;;
    trust)
      as_owner "$OWNER_PY" "$CODE/preprocessor/owner_trust.py" seed --ea-dir "$(config_tree)" \
        --confirmed "$CONFIRMED" ;;
    mediation)
      if ! mac_label ea-mail-mediator >/dev/null; then
        red "  waits for the hardened services (the mediator's LaunchDaemon)"
        return 1
      fi
      bash "$CODE/deploy/enable-mail-mediation.sh" ;;
    cron)
      if ! mac_done services; then
        red "  waits for the hardened services ($LIVE)"
        return 1
      fi
      as_owner bash "$CODE/scripts/install/setup.sh" --install-cron --non-interactive ;;
  esac
}

# The steps: the same loop as Linux, with one screen before any change.
# Sets INSTALL_FAILED to the steps that failed.
mac_install_steps(){
  local u todo="" n=0 i=0 failed_units="" profile ts
  if [ -z "$REAL_HOME" ]; then
    red "no home for $REAL_USER in the directory service (dscl): the install's root steps are skipped"
    return 0
  fi
  # Setup's code needs Python 3.10 or newer, and Apple's python3 is 3.9. An
  # older one stops with a trace no person can read, so say it here, before
  # any install step. The audit loop after this asks nothing of it.
  if [ -z "$OWNER_PY" ] || ! py_supported "$OWNER_PY"; then
    red "The install's root steps need Python 3.10 to 3.14, and ${OWNER_PY:-python3} is older, newer or missing."
    red "Run ./install.sh first: it finds a supported python3 and records it. Or: brew install python@3.12. Nothing was changed."
    exit 1
  fi
  read_plan
  [ -n "$PLAN_JSON" ] || red "could not read setup's config as $REAL_USER (owner_trust.py plan): the web chat step is skipped"
  for u in $MAC_UNITS; do
    mac_applies "$u" || continue
    mac_done "$u" && continue
    todo="$todo $u"; n=$((n + 1))
  done
  # Every step done: one line, except under --plan, which lists each step
  # as done so the person sees what was checked.
  if [ "$PLAN" != 1 ] && [ -z "$todo" ] && { [ -z "$PLAN_JSON" ] || [ "$(plan_get must)" = 0 ]; }; then
    grn "The install's root steps: all done."
    return 0
  fi
  bold "The install's root steps on macOS (each runs only when its check finds it missing)"
  for u in $MAC_UNITS; do
    mac_applies "$u" || continue
    case " $todo " in
      *" $u "*) echo "  to do  $(mac_title "$u"): $(mac_what "$u")" ;;
      *)        echo "  done   $(mac_title "$u")"
                if [ "$u" = web-serve ] && [ "$PLAN" = 1 ] && ts="$(mac_tailscale)"; then
                  serve_read "$ts"
                  echo "           $(serve_line)"
                fi ;;
    esac
  done
  if [ -n "$(plan_get refusals)" ]; then
    red "  setup's config cannot be taken as it is: $(plan_get refusals)"
  fi
  if [ "$PLAN" = 1 ]; then
    [ -z "$todo" ] && grn "  Every step is done."
    return 0
  fi
  profile="$(plan_get profile)"
  # The one screen: every value at once, before anything changes.
  as_owner rm -f "$CONFIRMED" 2>/dev/null
  if ! as_owner "$OWNER_PY" "$CODE/preprocessor/owner_trust.py" confirm --ea-dir "$(config_tree)" \
        --out "$CONFIRMED" --ask \
        --show "your account=$REAL_USER (home $REAL_HOME)" \
        --show "$PRODUCT's account=ea-bot (home $EA_BOT_HOME)" \
        --show "code=$CODE" \
        --show "mode=${profile:-assistant}" \
        --show "steps to run=$(echo $todo | sed 's/ /, /g')"; then
    red "Nothing was changed."
    exit 1
  fi
  trap 'as_owner rm -f "$CONFIRMED" 2>/dev/null' EXIT
  # The screen read ea-bot's copy a second time. When its serve values are
  # not the ones this run read first, the copy changed in between.
  if [ -n "$PLAN_JSON" ] && ! plan_is_confirmed; then
    red "Setup's config changed while this ran: the web chat's values on the screen are not the ones read before it."
    red "Nothing was changed. Check $(config_tree)/config/ea-config.json, then run this again."
    exit 1
  fi
  for u in $todo; do
    i=$((i + 1))
    bold "Step $i of $n: $(mac_title "$u")"
    if mac_done "$u"; then
      grn "  done by an earlier step"
      continue
    fi
    echo "  What: $(mac_what "$u")"
    echo "  Why:  $(mac_why "$u")"
    if mac_run "$u"; then
      grn "  $(mac_title "$u"): done"
    else
      red "  $(mac_title "$u"): failed (see above); the steps after it still run"
      failed_units="$failed_units $u"
    fi
  done
  INSTALL_FAILED="$failed_units"
}
