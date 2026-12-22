#!/usr/bin/env bash
# apply-host.sh: the one root command, for the install and for every update.
#
#     sudo bash deploy/apply-host.sh                  # a new install: from your checkout
#     sudo bash /opt/ea-system/deploy/apply-host.sh   # after setup and after any update
#     sudo bash ... --plan                            # say what it would run, change nothing
#
# It first takes the install's own root steps, in order, each only when its
# check finds it missing, each saying what it does and why before it runs.
# On macOS that order is deploy/apply-host-macos.sh, which this script
# sources: the same contract with dscl and launchctl, the services as
# LaunchDaemons and mail mediation after them. On Linux:
#
#   service-account  the ea-bot user and its copy of the code (scripts/install/setup-ea-user.sh)
#   overlay          the install overlay every session reads (preprocessor/install_overlay.py)
#   bot-login        ea-bot's year-long Claude login (scripts/install/ea-bot-token.sh)
#   harden           the services from /opt/ea-system (deploy/harden-permissions.sh)
#   web-serve        the web chat on the tailnet (tailscale serve), on a web chat install:
#                    on the chat's private Unix socket, which the bot opens once the
#                    services run (so this step comes after them). A route that is
#                    there already, on the socket or over loopback TCP, is left as it is
#   trust            your private settings, when a value to trust is new after the
#                    hardening (preprocessor/owner_trust.py seed)
#   cron             the owner's cron lines, pointed there (scripts/install/setup.sh --install-cron)
#
# Before the first of them changes anything, one screen shows every value the
# run uses (preprocessor/owner_trust.py confirm, as you): each value whose
# wrong copy would hand ea-bot a credential or a send path is typed back, and
# the rest take one yes. The hardening seed then takes the confirmed values.
# On an install where every one of these is done (every update), this part
# says so in one line and asks nothing; --plan lists each step as done, so
# the person sees what was checked.
#
# Then it runs the daily boundary audit (scripts/boundary-audit.py) as you,
# takes each warning or failure whose fix is one of the root scripts below,
# runs those scripts once each in a safe order, and audits again. A step whose
# check already passes is not run. What it cannot fix itself it prints, with
# the audit's own instructions. Each script it runs also works on its own.
set -uo pipefail

REAL_USER="${SUDO_USER:-}"
CODE="$(cd "$(dirname "$0")/.." && pwd)"
PLAN=0
case "${1:-}" in
  "") ;;
  --plan) PLAN=1 ;;
  *) echo "usage: sudo bash $0 [--plan]" >&2; exit 2 ;;
esac

red(){ printf '\033[31m%s\033[0m\n' "$*"; }
grn(){ printf '\033[32m%s\033[0m\n' "$*"; }
bold(){ printf '\n\033[1m%s\033[0m\n' "$*"; }

[ "$(id -u)" = 0 ] || { red "run as root: sudo bash $0"; exit 1; }
[ -n "$REAL_USER" ] && [ "$REAL_USER" != root ] || { red "run it with sudo from your own account"; exit 1; }
case "$CODE" in
  /Users/ea-bot/*|/home/ea-bot/*) red "run the copy in /opt/ea-system (or your own checkout), not the resident's tree"; exit 1 ;;
esac

# The root scripts, in the order they run, each with what it does in plain
# words. Only these run; any other fix is printed for you to do by hand.
ORDER="harden-permissions deny-resident-cron enable-mail-mediation pin-auth-dir enable-resident-netpolicy ssh-deny-resident stage-proc-hidepid enable-graph-gate"

# On macOS the services are LaunchDaemons that deploy/macos/install-services.sh
# writes. Four scripts run there as on Linux: mail mediation, the network
# policy (pf rules there: deploy/macos/resident-netpolicy.sh), ssh's DenyUsers
# drop-in (macOS includes sshd_config.d too) and the cron and at deny lines
# (deny-resident-cron.sh, the Mac form of the hardening's scheduling step;
# on Linux the hardening does it and the audit names that). The others have
# no macOS form: they call systemctl, bind mounts or /proc, and would
# stop part-way or change the wrong thing, so the audit's findings for them
# are printed as not available, not as steps, except a hardening line about
# the services, whose macOS fix is printed to do by hand. The install's own
# root steps have a macOS order of their own (deploy/apply-host-macos.sh),
# whose services step is the macOS form of the hardening.
OS="$(uname -s)"
OS_LABEL="$OS"
RUNNABLE="$ORDER"
[ "$OS" = Darwin ] && { RUNNABLE="deny-resident-cron enable-mail-mediation enable-resident-netpolicy ssh-deny-resident"; OS_LABEL=macOS; }
what(){
  case "$1" in
    harden-permissions)        echo "runs your services from /opt with your private settings files, and denies cron to $PRODUCT's user, ea-bot" ;;
    deny-resident-cron)        echo "denies cron and at to $PRODUCT's user, ea-bot, so it cannot schedule a job of its own" ;;
    enable-mail-mediation)     echo "keeps the mail tokens yours: $PRODUCT reads and drafts mail only through your mediator" ;;
    pin-auth-dir)              echo "makes the token folder and the folder above it mount points, so $PRODUCT's user, ea-bot, cannot rename them" ;;
    enable-resident-netpolicy) echo "blocks $PRODUCT's user, ea-bot, from this machine's own services and your local network" ;;
    ssh-deny-resident)         echo "stops anyone from logging in over ssh as $PRODUCT's user, ea-bot" ;;
    stage-proc-hidepid)        echo "hides other users' processes from $PRODUCT's user, ea-bot (takes effect after a reboot)" ;;
    enable-graph-gate)         echo "repairs the Graph gate on an install that has it: its user, its code and the Microsoft sign-in it holds (the mode stays)" ;;
  esac
}

# ── The install's own root steps (Linux) ─────────────────────────────

# The owner-owned code tree harden-permissions.sh makes (EA_LIVE_DIR, as in
# scripts/install/setup.sh; sudo resets the environment, so only a test or a
# root shell sets it).
LIVE="${EA_LIVE_DIR:-/opt/ea-system}"
REAL_HOME="$(getent passwd "$REAL_USER" 2>/dev/null | cut -d: -f6)"
bot_home(){ local h; h="$(getent passwd ea-bot 2>/dev/null | cut -d: -f6)"; echo "${h:-/home/ea-bot}"; }
EA_BOT_HOME="$(bot_home)"
PRIV="$REAL_HOME/.ea-private"
CONFIRMED="$PRIV/apply-host-confirmed.json"
INSTALL_UNITS="service-account overlay bot-login harden web-serve trust cron"
# The python3 your own processes use: the one install.sh chose, else the system's.
OWNER_PY=/usr/bin/python3
[ -x "$REAL_HOME/.local/share/ea-system/bin/python3" ] && OWNER_PY="$REAL_HOME/.local/share/ea-system/bin/python3"
OWNER_PATH="$REAL_HOME/.local/share/ea-system/bin:$REAL_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
PRODUCT="$("$OWNER_PY" -I "$CODE/scripts/install/product_name.py" 2>/dev/null)" || PRODUCT=""
[ -n "$PRODUCT" ] || PRODUCT=Tacitus

# Your steps run as you, never as root: they read files in ea-bot's space,
# and your ownership checks decide what is taken from there.
as_owner(){
  runuser -u "$REAL_USER" -- env -i HOME="$REAL_HOME" USER="$REAL_USER" LOGNAME="$REAL_USER" \
    PATH="$OWNER_PATH" TERM="${TERM:-dumb}" EA_DIR="$EA_BOT_HOME/.ea" EA_PRIVATE_DIR="$PRIV" \
    EA_BOT_HOME="$EA_BOT_HOME" "$@"
}
as_bot(){ runuser -u ea-bot -- env -i HOME="$EA_BOT_HOME" PATH=/usr/bin:/bin EA_DIR="$EA_BOT_HOME/.ea" "$@"; }

# The config setup wrote: still in your home before the service account
# moves it, in ea-bot's home after.
config_tree(){
  if [ -d "$REAL_HOME/.ea" ] && [ ! -L "$REAL_HOME/.ea" ]; then echo "$REAL_HOME/.ea"; else echo "$EA_BOT_HOME/.ea"; fi
}

# What the hardening seed would have you confirm, and the web chat's serve
# values (owner_trust.py plan, as you, a read). plan_get KEY prints one field.
PLAN_JSON=""
read_plan(){
  PLAN_JSON="$(as_owner "$OWNER_PY" "$CODE/preprocessor/owner_trust.py" plan --ea-dir "$(config_tree)" 2>/dev/null)" || PLAN_JSON=""
}
plan_get(){
  printf '%s' "$PLAN_JSON" | python3 -I -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    sys.exit(0)
s = d.get("serve") or {}
print({"profile": d.get("profile") or "", "must": len(d.get("must") or []),
       "web": 1 if d.get("web") else 0, "https": s.get("https_port", ""),
       "path": s.get("path", ""), "port": s.get("port", ""), "unix": s.get("unix", ""),
       "refusals": "; ".join(d.get("refusals") or [])}.get(sys.argv[1], ""))
' "$1"
}
# The web chat's two targets for tailscale serve. On Linux the chat opens a
# Unix socket in your private folder, where the kernel names the process
# that connected, so only the Tailscale daemon's requests carry your login
# (docs/security-owner-steps.md, step 3). Loopback TCP is the weaker way: it
# is the target on macOS, which has no such socket, and on a chat block that
# turns the socket off.
serve_tcp(){ echo "http://127.0.0.1:$(plan_get port)$(plan_get path)"; }
serve_target(){
  local sock; sock="$(plan_get unix)"
  if [ "$OS" != Darwin ] && [ -n "$sock" ]; then echo "unix:$sock"; else serve_tcp; fi
}
serve_args(){ echo "--bg --https=$(plan_get https) --set-path $(plan_get path) $(serve_target)"; }
# What tailscale serve has for the chat now: "unix" (a Unix socket target on
# the chat's path, the chat's own or one you chose), "tcp" (the chat's
# loopback port) or "none". Read from `tailscale serve status`; $1 is the
# tailscale command.
serve_found(){
  local st sock path
  st="$("${1:-tailscale}" serve status 2>/dev/null)" || st=""
  sock="$(plan_get unix)"; path="$(plan_get path)"
  if [ -n "$sock" ] && printf '%s\n' "$st" | grep -qF "unix:$sock"; then echo unix
  elif printf '%s\n' "$st" | grep -F -- " $path " | grep -qF "unix:"; then echo unix
  elif printf '%s\n' "$st" | grep -qF "$(serve_tcp)"; then echo tcp
  else echo none; fi
}
# One line for --plan under a done web chat step: which route was found.
serve_found_line(){
  case "$(serve_found "${1:-tailscale}")" in
    unix) echo "tailscale serve reaches it on a private Unix socket, the strong way" ;;
    tcp)  if [ "$OS" != Darwin ] && [ -n "$(plan_get unix)" ]; then
            echo "tailscale serve reaches it over loopback TCP, the weaker way, and this step leaves it so: to move it to the chat's private socket, run  sudo tailscale serve $(serve_args)"
          else
            echo "tailscale serve reaches it over loopback TCP"
          fi ;;
  esac
}

TOKEN_PROBE='import json,sys
try:
    d = json.load(open(sys.argv[1]))
except Exception:
    sys.exit(1)
sys.exit(0 if isinstance(d, dict) and (d.get("env") or {}).get("CLAUDE_CODE_OAUTH_TOKEN") else 1)'

unit_title(){
  case "$1" in
    service-account) echo "the service account" ;;
    overlay)         echo "the install overlay" ;;
    bot-login)       echo "ea-bot's Claude login" ;;
    web-serve)       echo "the web chat on your tailnet" ;;
    harden)          echo "the hardened services" ;;
    trust)           echo "your private settings" ;;
    cron)            echo "the cron lines" ;;
  esac
}
unit_what(){
  case "$1" in
    service-account) echo "creates the user ea-bot that $PRODUCT runs as, moves ~/.ea into its home, gives it a Claude Code of its own and turns mail mediation on (scripts/install/setup-ea-user.sh)" ;;
    overlay)         echo "writes your institution's facts into the install overlay, the file every $PRODUCT session reads (install_overlay.py render, then install)" ;;
    bot-login)       echo "signs ea-bot in to Claude with a token that lasts about a year: open the link it prints, approve, paste the code back, then paste the token it shows (scripts/install/ea-bot-token.sh)" ;;
    web-serve)       echo "publishes the web chat on your tailnet only, on the chat's private socket where this machine has one: tailscale serve $(serve_args)" ;;
    harden)          echo "copies the code to $LIVE, which ea-bot cannot change, writes your private settings from the values you confirmed, and writes and starts the services (deploy/harden-permissions.sh)" ;;
    trust)           echo "copies the values you confirmed into your private folder, where your own processes read them (owner_trust.py seed)" ;;
    cron)            echo "installs your cron lines, pointed at $LIVE (scripts/install/setup.sh --install-cron)" ;;
  esac
}
unit_why(){
  case "$1" in
    service-account) echo "a message that tricks $PRODUCT then cannot reach your files, your tokens or your Send button" ;;
    overlay)         echo "each session then knows your institution's mail domains and meeting link" ;;
    bot-login)       echo "$PRODUCT works through a Claude login of its own, kept apart from yours" ;;
    web-serve)       echo "your phone reaches the chat at this address, and only devices on your tailnet can" ;;
    harden)          echo "a tricked $PRODUCT then cannot change what runs as you" ;;
    trust)           echo "your processes then trust only the values you confirmed, never ea-bot's copy" ;;
    cron)            echo "the briefings and the ledger upkeep then run on their own schedule" ;;
  esac
}
# 0 when the step applies to this install.
unit_applies(){
  case "$1" in
    web-serve) [ "$(plan_get web)" = 1 ] ;;
    # After a first install the hardening seed has run; a value new since
    # then (the EA-Managed calendar named later) is seeded on its own.
    trust) unit_done harden && [ "$(plan_get must)" != 0 ] && [ -n "$PLAN_JSON" ] ;;
    *) return 0 ;;
  esac
}
# 0 when the step's check finds it done.
unit_done(){
  case "$1" in
    service-account)
      id ea-bot >/dev/null 2>&1 && [ -L "$REAL_HOME/.ea" ] && [ -e "$EA_BOT_HOME/ea-system/CLAUDE.md" ] \
        && runuser -u "$REAL_USER" -- sudo -n -u ea-bot true >/dev/null 2>&1 ;;
    overlay) id ea-bot >/dev/null 2>&1 && [ -e "$EA_BOT_HOME/ea-system/CLAUDE.local.md" ] ;;
    bot-login)
      id ea-bot >/dev/null 2>&1 || return 1
      as_bot test -e "$EA_BOT_HOME/.claude/.credentials.json" 2>/dev/null \
        || as_bot /usr/bin/python3 -I -c "$TOKEN_PROBE" "$EA_BOT_HOME/.claude/settings.json" 2>/dev/null ;;
    # A route on the chat's Unix socket counts, and so does one over
    # loopback TCP: this step never replaces a route that is there.
    web-serve)
      [ -n "$(plan_get port)" ] || return 1
      [ "$(serve_found)" != none ] ;;
    harden) [ -L "$LIVE" ] || [ -f "$LIVE/.deployed-commit" ] ;;
    trust) read_plan; [ -n "$PLAN_JSON" ] && [ "$(plan_get must)" = 0 ] ;;
    cron) crontab -l -u "$REAL_USER" 2>/dev/null | grep -v '^[[:space:]]*#' | grep -qF "$LIVE/" ;;
  esac
}
unit_run(){
  case "$1" in
    service-account)
      EA_APPLY_HOST=1 bash "$CODE/scripts/install/setup-ea-user.sh" || return 1
      EA_BOT_HOME="$(bot_home)" ;;
    overlay)
      as_bot /usr/bin/python3 "$EA_BOT_HOME/ea-system/preprocessor/install_overlay.py" render \
        && as_owner "$OWNER_PY" "$CODE/preprocessor/install_overlay.py" install --tree "$EA_BOT_HOME/ea-system" ;;
    bot-login)
      if [ ! -t 0 ]; then
        red "  this step needs a terminal: run  bash $CODE/scripts/install/ea-bot-token.sh  in one"
        return 1
      fi
      bash "$CODE/scripts/install/ea-bot-token.sh" ;;
    web-serve)
      if [ -z "$(plan_get port)" ]; then
        red "  the web chat has no address yet: answer setup's chat screen (this machine's tailnet name), then run this again"
        return 1
      fi
      if ! command -v tailscale >/dev/null 2>&1; then
        red "  Tailscale is not installed: install it and sign in on this machine and your phone (docs/SETUP.md 'Web chat'), then run this again"
        return 1
      fi
      local sock found
      sock="$(plan_get unix)"; found="$(serve_found)"
      if [ "$found" != none ]; then
        # Never from the socket back to TCP, and never over a route you made.
        grn "  left as it is: $(serve_found_line)"
        return 0
      fi
      if [ -n "$sock" ]; then
        [ -S "$sock" ] || echo "  the chat opens $sock when it starts; until then the address answers with an error"
        if tailscale serve --bg --https="$(plan_get https)" --set-path "$(plan_get path)" "unix:$sock"; then
          return 0
        fi
        if tailscale serve status 2>/dev/null | grep -qF "unix:"; then
          red "  tailscale serve reported an error, and a Unix socket route is there: it is left as it is"
          return 1
        fi
        red "  this Tailscale did not take the chat's private socket as a target (an older release does not)."
        echo "  Publishing over loopback TCP instead, the weaker way. Upgrade Tailscale, then run the line the doctor's 'web chat: Tailscale sign-in' row prints."
      fi
      tailscale serve --bg --https="$(plan_get https)" --set-path "$(plan_get path)" "$(serve_tcp)" ;;
    harden)
      if [ -f "$CONFIRMED" ]; then
        bash "$CODE/deploy/harden-permissions.sh" --confirmed "$CONFIRMED"
      else
        bash "$CODE/deploy/harden-permissions.sh"
      fi ;;
    trust)
      as_owner "$OWNER_PY" "$CODE/preprocessor/owner_trust.py" seed --ea-dir "$(config_tree)" \
        --confirmed "$CONFIRMED" ;;
    cron)
      if ! unit_done harden; then
        red "  waits for the hardened services ($LIVE)"
        return 1
      fi
      as_owner bash "$CODE/scripts/install/setup.sh" --install-cron --non-interactive ;;
  esac
}

install_steps(){
  local u todo="" n=0 i=0 failed_units="" profile
  if [ "$OS" = Darwin ]; then
    # macOS: its own order, the same contract (deploy/apply-host-macos.sh).
    . "$CODE/deploy/apply-host-macos.sh"
    mac_install_steps
    return 0
  fi
  if [ -z "$REAL_HOME" ]; then
    red "no home for $REAL_USER in the passwd file: the install's root steps are skipped"
    return 0
  fi
  # Setup's code needs Python 3.10 or newer. An older one stops with a trace
  # no person can read, so say it here, before any install step. The audit
  # loop below asks nothing of it.
  if ! "$OWNER_PY" -I -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    red "The install's root steps need Python 3.10 or newer, and $OWNER_PY is older or missing."
    red "Run ./install.sh first: it finds a new enough python3 and records it. Nothing was changed."
    exit 1
  fi
  read_plan
  [ -n "$PLAN_JSON" ] || red "could not read setup's config as $REAL_USER (owner_trust.py plan): the web chat step is skipped"
  for u in $INSTALL_UNITS; do
    unit_applies "$u" || continue
    unit_done "$u" && continue
    todo="$todo $u"; n=$((n + 1))
  done
  if [ "$PLAN" != 1 ] && [ -z "$todo" ] && { [ "$(plan_get must)" -eq 0 ] 2>/dev/null || [ -z "$PLAN_JSON" ]; }; then
    grn "The install's root steps: all done."
    return 0
  fi
  bold "The install's root steps (each runs only when its check finds it missing)"
  for u in $INSTALL_UNITS; do
    unit_applies "$u" || continue
    case " $todo " in
      *" $u "*) echo "  to do  $(unit_title "$u"): $(unit_what "$u")" ;;
      *)        echo "  done   $(unit_title "$u")"
                [ "$u" = web-serve ] && [ "$PLAN" = 1 ] && echo "           $(serve_found_line)" ;;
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
  for u in $todo; do
    i=$((i + 1))
    bold "Step $i of $n: $(unit_title "$u")"
    if unit_done "$u"; then
      grn "  done by an earlier step"
      continue
    fi
    echo "  What: $(unit_what "$u")"
    echo "  Why:  $(unit_why "$u")"
    if unit_run "$u"; then
      grn "  $(unit_title "$u"): done"
    else
      red "  $(unit_title "$u"): failed (see above); the steps after it still run"
      failed_units="$failed_units $u"
    fi
  done
  INSTALL_FAILED="$failed_units"
}

INSTALL_FAILED=""
install_steps || exit 1

# ── The boundary audit and the root scripts it names ─────────────────

# The audit exits 1 when a check fails, which is when its findings matter
# most; under pipefail that status read as "the audit did not run". Whether
# it ran is for findings to say: no JSON on stdout, no findings.
audit_json(){
  sudo -u "$REAL_USER" -H "$OWNER_PY" "$CODE/scripts/boundary-audit.py" --dry-run --json 2>/dev/null
  return 0
}

# Each non-passing check: its status, which root script fixes it ("-" when
# the fix is not one of ours), its name, its fix and what it found, one
# line each, tab-separated.
findings(){
  python3 -c '
import json, re, sys
order = sys.argv[1].split()
try:
    results = json.load(sys.stdin)["results"]
except Exception:
    sys.exit(3)
for r in results:
    if r.get("status") == "PASS":
        continue
    m = re.search(r"deploy/([a-z-]+)\.sh", r.get("fix") or "")
    name = m.group(1) if m and m.group(1) in order else "-"
    one = lambda v: " ".join(str(v or "").split())
    print("\t".join([r["status"], name, one(r.get("name")), one(r.get("fix")), one(r.get("detail"))]))
' "$ORDER"
}

# Each audit line for root script s as "<pre><its label>: what it found",
# the label being its name up to the first colon: the name says what the
# check wants, the detail what it found. With no detail, its name.
FOUND='$2 == s {l = $3; sub(/:.*/, "", l); print pre ($5 != "" ? l ": " $5 : $3)}'
# A line no root script here fixes: its status and name, what it found, and
# the audit's fix.
BY_HAND='{print "  " $1 ": " $3; if ($5 != "") print "      found: " $5; if ($4 != "") print "      fix: " $4}'

# The exit code: 1 when an install step above failed.
finish(){ [ -z "$INSTALL_FAILED" ] || { red "failed:$INSTALL_FAILED"; exit 1; }; exit "${1:-0}"; }

bold "Checking this machine (the daily boundary audit, run as $REAL_USER)"
before="$(audit_json | findings)" || { red "the audit did not run: try  python3 $CODE/scripts/boundary-audit.py --dry-run"; exit 1; }
if [ -z "$before" ]; then
  grn "Every check passes. Nothing to do."
  finish 0
fi
# On macOS, deploy/macos/install-services.sh is the Mac form of the hardening
# for the services and the settings they trust, and the audit names the Mac
# forms of its scheduling lines there (deny-resident-cron.sh; the launchd
# agents by hand). So a line that names harden-permissions is a step by hand
# there, with that fix; an older audit's resident lines stay not available.
if [ "$OS" = Darwin ]; then
  before="$(printf '%s\n' "$before" | awk -F'\t' -v OFS='\t' '
    $2 == "harden-permissions" && $3 !~ /^resident (cron|units):/ {
      $2 = "-"; $4 = "sudo bash deploy/macos/install-services.sh, from your checkout (the Mac form of this fix)" }
    { print }')"
fi

todo=""
unavailable=""
for s in $ORDER; do
  if printf '%s\n' "$before" | awk -F'\t' -v s="$s" '$2 == s' | grep -q .; then
    case " $RUNNABLE " in
      *" $s "*) todo="$todo $s" ;;
      *) unavailable="$unavailable $s" ;;
    esac
  fi
done

if [ -n "$todo" ]; then
  bold "Steps to run"
  for s in $todo; do
    echo "  $s: $(what "$s")"
    printf '%s\n' "$before" | awk -F'\t' -v s="$s" -v pre="      because: " "$FOUND"
  done
fi
# Only on macOS: the lines whose fix has no macOS form. Each says what its
# audit line found, not all that the Linux script does, and the note says
# why they stay without pointing at anything else on the screen.
if [ -n "$unavailable" ]; then
  bold "Not available on $OS_LABEL yet"
  for s in $unavailable; do
    printf '%s\n' "$before" | awk -F'\t' -v s="$s" -v pre="  " "$FOUND"
  done
  echo "  The scripts that fix these are written for Linux and do not run on a Mac."
  echo "  Every Mac shows these lines for now, and this command does not fail on them."
fi
manual="$(printf '%s\n' "$before" | awk -F'\t' '$2 == "-"')"
if [ -n "$manual" ]; then
  bold "Not fixed by this command (do these by hand)"
  printf '%s\n' "$manual" | awk -F'\t' "$BY_HAND"
fi
[ "$PLAN" = 1 ] && { echo; echo "  (--plan: nothing changed)"; exit 0; }
if [ -z "$todo" ]; then
  # Nothing this command can run here: every finding is by hand or not
  # available on this OS. That is the expected state of a macOS install.
  [ -z "$manual" ] && [ -n "$unavailable" ] && finish 0
  finish 1
fi

failed=""
for s in $todo; do
  bold "Running $s: $(what "$s")"
  if [ "$s" = harden-permissions ] && [ -f "$CONFIRMED" ]; then
    if bash "$CODE/deploy/$s.sh" --confirmed "$CONFIRMED"; then grn "  $s: done"; else red "  $s: failed (see above)"; failed="$failed $s"; fi
  elif bash "$CODE/deploy/$s.sh"; then grn "  $s: done"; else red "  $s: failed (see above)"; failed="$failed $s"; fi
done

bold "Checking again"
after="$(audit_json | findings)" || after="?"
if [ -z "$after" ]; then
  grn "Every check passes."
else
  printf '%s\n' "$after" | awk -F'\t' "$BY_HAND"
fi
[ -z "$failed" ] || { red "failed:$failed"; exit 1; }
# A line whose script has no form on this system (on macOS: the process
# view, the auth pin) stays after every run there, as
# it does before one, and does not fail this command either way.
left="$(printf '%s\n' "$after" | awk -F'\t' -v order=" $ORDER " -v runnable=" $RUNNABLE " '
  NF && !(index(order, " " $2 " ") && !index(runnable, " " $2 " "))')"
[ -z "$left" ] || finish 1
finish 0
