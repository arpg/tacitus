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
#   bot-login        ea-bot's year-long Claude login (scripts/install/ea-bot-token.sh), when
#                    Claude is one of the models you picked in install.sh (deploy/models.sh)
#   harden           the services from /opt/ea-system (deploy/harden-permissions.sh)
#   trust            your private settings, when a value to trust is new after the
#                    hardening (preprocessor/owner_trust.py seed)
#   web-serve        the web chat on the tailnet (tailscale serve), on a web chat install:
#                    on the chat's private Unix socket, which the bot opens once the
#                    services run (so this step comes after them). Its values are read
#                    again from your private chat.json, never from ea-bot's copy. A route
#                    to the chat that is there already, on its socket, on a socket of
#                    yours or over loopback TCP, is left as it is; any other route on the
#                    chat's address is named and the step fails without changing it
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
# The Graph gate's script installs from a git commit, so from a tree with no
# git data (/opt/ea-system) it is one of those, a command for your checkout,
# unless the updater keeps the history of its releases here.
set -uo pipefail

REAL_USER="${SUDO_USER:-}"
CODE="$(cd "$(dirname "$0")/.." && pwd)"
PLAN=0
case "${1:-}" in
  "") ;;
  --plan) PLAN=1 ;;
  *) echo "usage: sudo bash $0 [--plan]" >&2; exit 2 ;;
esac

# Every step this command runs leaves the audit to its own last look, which
# runs the audit once as the owner (deploy/audit-refresh.sh).
. "$CODE/deploy/audit-refresh.sh"
export EA_AUDIT_REFRESH=later
. "$CODE/deploy/models.sh"
AUDIT_DONE=""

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
# writes. Five scripts run there as on Linux: mail mediation, the network
# policy (pf rules there: deploy/macos/resident-netpolicy.sh), ssh's DenyUsers
# drop-in (macOS includes sshd_config.d too), the cron and at deny lines
# (deny-resident-cron.sh, the Mac form of the hardening's scheduling step;
# on Linux the hardening does it and the audit names that) and the Graph gate
# (its Mac parts: deploy/macos/graph-gate.sh). The others have
# no macOS form: they call systemctl, bind mounts or /proc, and would
# stop part-way or change the wrong thing, so the audit's findings for them
# are printed as not available, not as steps, except a hardening line about
# the services, whose macOS fix is printed to do by hand. The install's own
# root steps have a macOS order of their own (deploy/apply-host-macos.sh),
# whose services step is the macOS form of the hardening.
OS="$(uname -s)"
OS_LABEL="$OS"
RUNNABLE="$ORDER"
[ "$OS" = Darwin ] && { RUNNABLE="deny-resident-cron enable-mail-mediation enable-resident-netpolicy ssh-deny-resident enable-graph-gate"; OS_LABEL=macOS; }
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
INSTALL_UNITS="service-account overlay bot-login harden trust web-serve cron"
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
       "seeded": 1 if d.get("seeded") else 0, "notes": "; ".join(d.get("notes") or []),
       "refusals": "; ".join(d.get("refusals") or [])}.get(sys.argv[1], ""))
' "$1"
}
# 0 when the serve values on the confirm screen (kept in its file) are the
# ones this run read into PLAN_JSON: ea-bot's copy did not change between
# the two reads.
plan_is_confirmed(){
  as_owner cat "$CONFIRMED" 2>/dev/null | python3 -I -c '
import json, sys
try:
    shown = json.load(sys.stdin).get("serve")
    read = json.loads(sys.argv[1]).get("serve")
except Exception:
    sys.exit(1)
sys.exit(0 if shown == read else 1)
' "$PLAN_JSON"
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
# What tailscale serve has on the chat's address now, read from `tailscale
# serve status --json`: the handler on exactly the chat's HTTPS port and
# path (the rule of the chat's own tailnet_source.parse_serve_unix for a
# socket target). It prints "<state><tab><detail>":
#   none     no handler there
#   unix     the chat's own socket, exactly (detail "missing": not there now)
#   other    another socket, which is yours and in a folder only you or root
#            can write (detail: the target)
#   tcp      the chat's loopback port and path, exactly
#   bad      anything else (detail: what and why): a socket in ea-bot's
#            space, one that is not yours or does not exist, a target that
#            is not the chat, two targets, or Funnel on for the address
#   unknown  the answer is not the serve config
# Arguments: HTTPS port, path, the chat's socket, the TCP target, your home
# (its owner is you), then the folders ea-bot controls.
SERVE_PROBE='import json, os, stat, sys
https, path, sock, tcp, home = sys.argv[1:6]
roots = [os.path.realpath(r) for r in sys.argv[6:] if r]
def out(state, detail=""):
    print(state + "\t" + detail)
    sys.exit(0)
text = sys.stdin.read().strip()
try:
    cfg = json.loads(text) if text else {}
except ValueError:
    out("unknown", "`tailscale serve status --json` did not print the serve config")
if not isinstance(cfg, dict):
    out("unknown", "`tailscale serve status --json` did not print the serve config")
want = path.rstrip("/") or "/"
found, funnel = set(), False
webs = cfg.get("Web")
for hostport, web in (webs.items() if isinstance(webs, dict) else ()):
    if str(hostport).rsplit(":", 1)[-1] != https or not isinstance(web, dict):
        continue
    handlers = web.get("Handlers")
    for mount, h in (handlers.items() if isinstance(handlers, dict) else ()):
        if (str(mount).rstrip("/") or "/") != want:
            continue
        proxy = h.get("Proxy") if isinstance(h, dict) else None
        found.add(proxy if isinstance(proxy, str) and proxy else "(not a proxy)")
        allow = cfg.get("AllowFunnel")
        if isinstance(allow, dict) and allow.get(hostport):
            funnel = True
if not found:
    out("none")
if len(found) > 1:
    out("bad", "it has more than one target (" + ", ".join(sorted(found)) + ")")
target = found.pop()
if funnel:
    out("bad", "Funnel is on for it, so " + target + " answers the public internet; turn it off with  "
        "sudo tailscale funnel --https=" + https + " off  and run this again")
try:
    owner = os.stat(home).st_uid
except OSError:
    out("unknown", "your home " + home + " could not be read")
if "unix:" in target:
    p = os.path.normpath(target.split("unix:", 1)[1].split("?", 1)[0])
    try:
        st = os.lstat(p)
    except OSError:
        st = None
    mine = st is not None and stat.S_ISSOCK(st.st_mode) and st.st_uid == owner
    if sock and p == os.path.normpath(sock):
        if st is None:
            out("unix", "missing")
        out("unix") if mine else out("bad", target + " is not a socket of yours")
    real = os.path.realpath(p)
    for r in roots:
        if real == r or real.startswith(r.rstrip("/") + "/"):
            out("bad", target + " is inside " + r + ", which the assistant controls")
    if st is None:
        out("bad", "no socket is at " + target + ", so the address answers with an error")
    if not mine:
        out("bad", target + " is not a socket of yours")
    try:
        d = os.stat(os.path.dirname(p))
    except OSError:
        out("bad", "the folder of " + target + " could not be read")
    if d.st_uid not in (0, owner) or d.st_mode & 0o022:
        out("bad", "another account can write the folder of " + target)
    out("other", target)
if target.rstrip("/") == tcp.rstrip("/"):
    out("tcp")
out("bad", "it proxies to " + target + ", which is not the chat")'
# serve_read [tailscale command]: sets SERVE_STATE and SERVE_DETAIL. A
# status call that fails is "unknown", never "none".
SERVE_STATE=""
SERVE_DETAIL=""
serve_read(){
  local st line
  if st="$("${1:-tailscale}" serve status --json 2>/dev/null)"; then
    line="$(printf '%s' "$st" | python3 -I -c "$SERVE_PROBE" "$(plan_get https)" "$(plan_get path)" \
      "$(plan_get unix)" "$(serve_tcp)" "$REAL_HOME" "$EA_BOT_HOME" "$(config_tree)" 2>/dev/null)"
    [ -n "$line" ] || line="unknown	the serve config could not be read"
  else
    line="unknown	\`tailscale serve status --json\` failed; is Tailscale running and signed in?"
  fi
  SERVE_STATE="${line%%	*}"
  SERVE_DETAIL="${line#*	}"
}
# 0 when the route serve_read found reaches the chat and is left as it is.
serve_ok(){ case "$SERVE_STATE" in unix|tcp|other) return 0 ;; *) return 1 ;; esac; }
# 0 when that route is one to tell the person about on every run: it is
# not on the chat's own socket where this machine has one.
serve_weak(){
  case "$SERVE_STATE" in
    other) return 0 ;;
    tcp) [ "$OS" != Darwin ] && [ -n "$(plan_get unix)" ] ;;
    *) return 1 ;;
  esac
}
# One line for the route serve_read found.
serve_line(){
  local fix
  fix="sudo tailscale serve $(serve_args)"
  case "$SERVE_STATE" in
    unix) if [ "$SERVE_DETAIL" = missing ]; then
            echo "tailscale serve reaches it on the chat's private Unix socket, the strong way; the socket is not there now (the chat opens it when it starts)"
          else
            echo "tailscale serve reaches it on a private Unix socket, the strong way"
          fi ;;
    other) echo "tailscale serve reaches it on $SERVE_DETAIL, a socket of yours that is not the chat's own, and this step leaves it so: to point it at the chat's socket, run  $fix" ;;
    tcp)  if serve_weak; then
            echo "tailscale serve reaches it over loopback TCP, the weaker way, and this step leaves it so: to move it to the chat's private socket, run  $fix"
          else
            echo "tailscale serve reaches it over loopback TCP"
          fi ;;
    unknown) echo "the route could not be read: $SERVE_DETAIL" ;;
    bad)  echo "tailscale serve has a route on the chat's address that this step does not take or change: $SERVE_DETAIL. The line that points it at the chat:  $fix" ;;
  esac
}
# What an older Tailscale says when it is given a socket as a target. Only
# this refusal sends the step to loopback TCP; any other error stops it.
SERVE_NO_UNIX='invalid argument format|supported schemes|unsupported scheme|unknown scheme|invalid target'
# Set by a step that ran, for its "done" line.
UNIT_NOTE=""

TOKEN_PROBE='import json,sys
try:
    d = json.load(open(sys.argv[1]))
except Exception:
    sys.exit(1)
sys.exit(0 if isinstance(d, dict) and (d.get("env") or {}).get("CLAUDE_CODE_OAUTH_TOKEN") else 1)'

# What the service account step says of Claude Code, with Claude picked.
own_claude(){ if models_want_claude "$REAL_HOME"; then printf 'gives it a Claude Code of its own and '; else printf 'and '; fi; }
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
    service-account) echo "creates the user ea-bot that $PRODUCT runs as, moves ~/.ea into its home, $(own_claude)turns mail mediation on (scripts/install/setup-ea-user.sh)" ;;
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
    bot-login) models_want_claude "$REAL_HOME" ;;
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
    # A route to the chat counts: on its own socket, on a socket of yours,
    # or over loopback TCP. This step never replaces a route that is there.
    web-serve)
      [ -n "$(plan_get port)" ] || return 1
      serve_read
      serve_ok ;;
    harden) [ -L "$LIVE" ] || [ -f "$LIVE/.deployed-commit" ] ;;
    trust) read_plan; [ -n "$PLAN_JSON" ] && [ "$(plan_get must)" = 0 ] ;;
    cron) grep -qF "$LIVE/" <<< "$(crontab -l -u "$REAL_USER" 2>/dev/null | grep -v '^[[:space:]]*#')" ;;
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
      # The values root gives to tailscale serve come from your private
      # chat.json only, which the hardening or the trust step wrote from the
      # screen you confirmed; install_steps read the plan again before this.
      if [ "$(plan_get seeded)" != 1 ]; then
        red "  waits for your private chat settings ($PRIV/chat.json), which the hardening writes from the values you confirmed: nothing was published"
        return 1
      fi
      local sock said rc
      sock="$(plan_get unix)"
      serve_read
      case "$SERVE_STATE" in
        none) ;;
        unix|tcp|other)
          # Never from the socket back to TCP, and never over a route you made.
          if serve_weak; then red "  left as it is: $(serve_line)"; else grn "  left as it is: $(serve_line)"; fi
          return 0 ;;
        *)
          # Unknown is not "none": nothing is published on a guess.
          red "  $(serve_line)"
          red "  nothing was published or changed"
          return 1 ;;
      esac
      [ -z "$(plan_get notes)" ] || echo "  $(plan_get notes)"
      if [ -n "$sock" ]; then
        [ -S "$sock" ] || echo "  the chat opens $sock when it starts; until then the address answers with an error"
        said="$(mktemp)"
        tailscale serve --bg --https="$(plan_get https)" --set-path "$(plan_get path)" "unix:$sock" 2>&1 | tee "$said"
        rc="${PIPESTATUS[0]}"
        if [ "$rc" = 0 ]; then
          rm -f "$said"
          return 0
        fi
        if ! grep -qiE "$SERVE_NO_UNIX" "$said"; then
          rm -f "$said"
          red "  tailscale serve reported an error (above). It is not the refusal an older release gives for a socket target, so nothing was published over TCP: fix it, then run this again"
          return 1
        fi
        rm -f "$said"
        red "  this Tailscale ($(tailscale version 2>/dev/null | head -n 1)) did not take the chat's private socket as a target (an older release does not)."
        echo "  Publishing over loopback TCP instead, the weaker way. Upgrade Tailscale, then run the line the doctor's 'web chat: Tailscale sign-in' row prints."
      fi
      tailscale serve --bg --https="$(plan_get https)" --set-path "$(plan_get path)" "$(serve_tcp)" || return 1
      UNIT_NOTE=" over loopback TCP, the weaker way" ;;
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
    # The web chat's route, when it is not on the chat's own socket.
    if unit_applies web-serve && serve_weak; then red "  the web chat: $(serve_line)"; fi
    return 0
  fi
  bold "The install's root steps (each runs only when its check finds it missing)"
  for u in $INSTALL_UNITS; do
    unit_applies "$u" || continue
    case " $todo " in
      *" $u "*) echo "  to do  $(unit_title "$u"): $(unit_what "$u")"
                if [ "$u" = web-serve ]; then
                  serve_read
                  case "$SERVE_STATE" in bad|unknown) red "           $(serve_line)" ;; esac
                fi ;;
      *)        echo "  done   $(unit_title "$u")"
                if [ "$u" = web-serve ]; then
                  serve_read
                  if serve_weak; then red "           $(serve_line)"
                  elif [ "$PLAN" = 1 ]; then echo "           $(serve_line)"; fi
                fi ;;
    esac
  done
  if [ -n "$(plan_get refusals)" ]; then
    red "  setup's config cannot be taken as it is: $(plan_get refusals)"
  fi
  [ -z "$(plan_get notes)" ] || echo "  the web chat: $(plan_get notes)"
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
    bold "Step $i of $n: $(unit_title "$u")"
    # After the hardening the web chat's values come from your private
    # chat.json, so the route is never built from ea-bot's copy.
    [ "$u" = web-serve ] && read_plan
    if unit_done "$u"; then
      grn "  done by an earlier step"
      continue
    fi
    echo "  What: $(unit_what "$u")"
    echo "  Why:  $(unit_why "$u")"
    UNIT_NOTE=""
    if unit_run "$u"; then
      grn "  $(unit_title "$u"): done$UNIT_NOTE"
    else
      red "  $(unit_title "$u"): failed (see above); the steps after it still run"
      failed_units="$failed_units $u"
    fi
  done
  INSTALL_FAILED="$failed_units"
}

INSTALL_FAILED=""
install_steps || exit 1

# With Codex picked, a Claude that ea-bot never signed in to does not count
# as set up: no work waits for it, and no check asks for its login. A look
# that did not run records nothing. With Claude alone the check stays red.
record_claude(){
  models_want_codex "$REAL_HOME" || return 0
  [ "$(as_bot /bin/sh -c "$CLAUDE_LOGIN_LOOK" sh "$EA_BOT_HOME" 2>/dev/null)" = no ] || return 0
  if ! as_owner "$OWNER_PY" "$CODE/preprocessor/model_routing.py" set-up --remove claude >/dev/null; then
    red "The list of models was not updated. As yourself, run: python3 $CODE/preprocessor/model_routing.py set-up --remove claude"
  elif models_want_claude "$REAL_HOME"; then
    echo "Claude is not signed in, so $PRODUCT uses Codex only. To add Claude, run: bash $CODE/scripts/install/ea-bot-token.sh"
  fi
}
[ "$PLAN" = 1 ] || record_claude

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

# The Graph gate's script installs the live release's commit where
# $LIVE is the updater's link (its gate_source), and else the commit of the
# tree it stands in; both deploys leave the git data out of /opt/ea-system.
# This is the script's own first check, short: it runs as you, and root looks
# for no other tree.
holds_gate_commit(){
  local commit=HEAD
  if [ -L "$LIVE" ]; then
    commit="$(as_owner cat "$LIVE/.deployed-commit" 2>/dev/null)"
    case "$commit" in ''|*[!0-9a-f]*) return 1 ;; esac
    as_owner git -C "$PRIV/update/tacitus.git" cat-file -e "$commit:preprocessor/graph_gate.py" 2>/dev/null && return 0
  fi
  as_owner git -C "$CODE" cat-file -e "$commit:preprocessor/graph_gate.py" 2>/dev/null
}
# On an install that updates itself, the gate's script runs as --update unless
# a line asks for the plain form, the repair. The repair stops a gate that has
# no Microsoft sign-in; the update leaves it up, to be signed in again.
gate_option(){
  [ -L "$LIVE" ] || return 0
  awk -F'\t' '$2 == "enable-graph-gate" && $4 ~ /enable-graph-gate\.sh$/ {plain = 1} END {if (!plain) print "--update"}' <<< "$before"
}
# The findings as they came, except from a tree without that commit: a line
# for the gate's script is then one to do by hand, its fix run from your git
# checkout.
gate_lines(){
  local lines; lines="$(cat)"
  if grep -qx enable-graph-gate <<< "$(cut -f2 <<< "$lines")" && ! holds_gate_commit; then
    printf '%s\n' "$lines" | awk -F'\t' -v OFS='\t' '
      $2 == "enable-graph-gate" {
        $2 = "-"; gsub(/[^ ]*deploy\/enable-graph-gate\.sh/, "<your git checkout>/deploy/enable-graph-gate.sh", $4) }
      { print }'
  else
    printf '%s\n' "$lines"
  fi
}

# The exit code: 1 when an install step above failed.
# The audit as the daily run makes it, once, after the last step: the status
# light follows its state file. Not on --plan, which changes nothing.
last_look(){
  [ "$PLAN" = 1 ] || [ -n "$AUDIT_DONE" ] && return 0
  AUDIT_DONE=1
  ( unset EA_AUDIT_REFRESH; audit_refresh "$REAL_USER" "$CODE" )
}
# With Codex picked, its sign-in is the next step: it is yours, not root's.
codex_next(){
  models_want_codex "$REAL_HOME" || return 0
  [ "$(as_bot /bin/sh -c "$CODEX_LOGIN_LOOK" sh "$EA_BOT_HOME" 2>/dev/null)" = no ] || return 0
  bold "Next: sign $PRODUCT in to Codex. As yourself, without sudo, run"
  echo "  bash $CODE/deploy/enable-codex.sh"
}
finish(){ last_look; codex_next; [ -z "$INSTALL_FAILED" ] || { red "failed:$INSTALL_FAILED"; exit 1; }; exit "${1:-0}"; }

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
before="$(printf '%s\n' "$before" | gate_lines)"

todo=""
unavailable=""
for s in $ORDER; do
  if [ -n "$(awk -F'\t' -v s="$s" '$2 == s' <<< "$before")" ]; then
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
  case "$manual" in
    *"<your git checkout>/deploy/enable-graph-gate.sh"*)
      echo "  The Graph gate's code comes from a git commit, and $CODE holds none. Your git checkout is"
      echo "  the folder you cloned $PRODUCT into (docs/security-owner-steps.md, step 4)." ;;
  esac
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
  opt=""; [ "$s" = enable-graph-gate ] && opt="$(gate_option)"
  if [ "$s" = harden-permissions ] && [ -f "$CONFIRMED" ]; then
    if bash "$CODE/deploy/$s.sh" --confirmed "$CONFIRMED"; then grn "  $s: done"; else red "  $s: failed (see above)"; failed="$failed $s"; fi
  elif bash "$CODE/deploy/$s.sh" ${opt:+"$opt"}; then grn "  $s: done"; else red "  $s: failed (see above)"; failed="$failed $s"; fi
done

bold "Checking again"
after="$(audit_json | findings | gate_lines)" || after="?"
last_look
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
