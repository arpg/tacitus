#!/usr/bin/env bash
#
# enable-resident-netpolicy.sh: a per-user network policy for the ea-bot
# service account. Run once, as root:  sudo bash deploy/enable-resident-netpolicy.sh
#
# The resident (ea-bot) runs the prompt-injectable LLM. On this host an
# injected turn would otherwise meet every service that trusts "anything
# local": the owner's dev servers, the board, Ollama, the web chat,
# Samba, CUPS, the Docker bridges and the tailnet peers. This loads an
# nftables table (inet ea_resident) whose output chain matches the resident's
# sockets (meta skuid) and refuses their connections to this host and to
# local networks, IPv4 and IPv6, except an allowlist of what the EA needs.
# The internet stays open, and no other user's traffic is touched.
#
# preprocessor/resident_netpolicy.py renders the rules and names every range
# and every allowlist entry with its reason. The allowlist:
#   dns    udp and tcp 53 to each nameserver in /etc/resolv.conf
#   decks  tcp 127.0.0.1:3050-3069, the EA's own deck servers (deck_serve.PORT_RANGE)
#   gateway tcp 127.0.0.1 on the tool gateway's port
# This host's tailnet addresses are refused like the rest of it: tcp 443
# there fronts every tailscale serve route, the owner's too. build-deck.sh's
# closing check runs through scripts/deck-bin/curl, which fetches the deck's
# loopback port after a mediated route check. A listener of the resident
# answers loopback clients only (tailscale serve reaches the deck servers
# there). A refused connect fails within a second
# (ICMP admin-prohibited), and the kernel log records it at a limited rate.
#
# tailscaled's local API is a Unix socket every local user may use, and the
# policy above never sees a connection tailscaled makes for a caller. So the
# same step denies the resident that socket's directory before the daemon
# makes the socket: a drop-in for the daemon's unit (ea-api-deny.conf) runs
# ExecStartPre=+ to put an ACL entry (setfacl -m u:ea-bot:-, and the same as
# the directory's default ACL, which the socket inherits) on the directory
# at every start. The path unit ea-tailscaled-api-deny puts the entry on
# the socket too, as a backstop. The step ends with one restart of the
# daemon, so no connection from before the deny survives; the tailnet drops
# for a few seconds then (run over the tailnet, the restart goes on after
# the step returns). The resident's own reads of tailscaled go through the
# mediated deck_serve.py read.
#
# Persistent: the rules file /etc/ea/resident-netpolicy.nft and the oneshot
# unit ea-resident-netpolicy.service, which loads it before network-pre.target
# at every boot. The table is the policy's own and nothing else in the
# ruleset is touched, so Docker's and Tailscale's rules stay as they are. Do
# not enable the stock nftables.service with the shipped /etc/nftables.conf:
# it starts with `flush ruleset`, which removes this table and Docker's rules
# alike (the unit orders itself after nftables.service, so a boot still ends
# with the table loaded).
#
# The rules name what this host has when the script runs: the resolver and
# the on-link prefixes. Re-run it after one of those
# changes; --status and the daily boundary audit report the drift.
#
# Owner-agnostic: it depends on the ea-bot account and on this host, not on
# who installed the EA. Idempotent: a re-run renders again and replaces the
# table in one nft transaction (systemctl reload), with no moment unfiltered.
# Reversible: --rollback removes the table, the unit and the rules file,
# and the local API deny (its units, its script and the ACL entry).
#
#     sudo bash deploy/enable-resident-netpolicy.sh             # install or refresh
#     sudo bash deploy/enable-resident-netpolicy.sh --status    # unit, table, counters, drift, probes
#     sudo bash deploy/enable-resident-netpolicy.sh --rollback  # remove it all
#     bash deploy/enable-resident-netpolicy.sh --print [--facts FILE]
#                                                  # the rules it would load; no root, changes nothing
#
# On macOS the same command loads the same policy as pf rules
# (deploy/macos/resident-netpolicy.sh, which this script runs there).
#
set -euo pipefail

RESIDENT=ea-bot
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ "$(uname -s)" = Darwin ]; then
    exec /bin/bash "$REPO_DIR/deploy/macos/resident-netpolicy.sh" "$@"
fi
POLICY_PY="$REPO_DIR/preprocessor/resident_netpolicy.py"
RULES_DIR=/etc/ea
RULES="$RULES_DIR/resident-netpolicy.nft"
UNIT_NAME=ea-resident-netpolicy.service
UNIT="/etc/systemd/system/$UNIT_NAME"
PY=/usr/bin/python3
[ -x "$PY" ] || PY="$(command -v python3 || true)"
# The deny of tailscaled's local API: a script, its oneshot unit and the
# path unit that runs it when tailscaled makes a new socket.
API_UNIT=ea-tailscaled-api-deny
API_SCRIPT=/usr/local/libexec/ea-tailscaled-api-deny.sh
API_SOCKETS="/run/tailscale/tailscaled.sock /var/snap/tailscale/common/socket/tailscaled.sock"
API_DIRS="/run/tailscale /var/snap/tailscale/common/socket"
API_DAEMONS="tailscaled.service snap.tailscale.tailscaled.service"
API_DROPIN=ea-api-deny.conf
UNIT_DIR=/etc/systemd/system
TMP=""
trap '[ -z "$TMP" ] || rm -f -- "$TMP"' EXIT

say(){ echo "[netpolicy] $*"; }
die(){ echo "[netpolicy] $*" >&2; exit 1; }
need_root(){
    [ "$(id -u)" -eq 0 ] || die "run as root: sudo bash deploy/enable-resident-netpolicy.sh ${1:-}"
}
policy(){ "$PY" -I "$POLICY_PY" "$@"; }

# Root runs the renderer from this checkout, so the checkout must not be one
# the resident can replace: nothing under its home.
trusted_repo(){
    local home
    [ -n "$PY" ] && [ -x "$PY" ] || die "python3 is required"
    [ -f "$POLICY_PY" ] || die "missing $POLICY_PY"
    home="$(getent passwd "$RESIDENT" | cut -d: -f6 || true)"
    [ -n "$home" ] || die "the $RESIDENT user does not exist (run scripts/install/setup-ea-user.sh first)"
    case "$(readlink -f "$REPO_DIR")/" in
        "$(readlink -f "$home")"/*)
            die "refusing to run code from $REPO_DIR, which is in the resident's home;" \
                "run the script from the owner's checkout or /opt/ea-system" ;;
    esac
}

nft_bin(){ command -v nft || die "nft is not installed (apt install nftables)"; }

write_unit(){  # $1 = the nft binary
    cat > "$UNIT" <<EOF
[Unit]
Description=EA resident network policy (nftables table inet ea_resident for $RESIDENT)
Documentation=file:$RULES
DefaultDependencies=no
Wants=network-pre.target
Before=network-pre.target
After=local-fs.target nftables.service
ConditionPathExists=$RULES

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=$1 -f $RULES
ExecReload=$1 -f $RULES
ExecStop=-$1 delete table inet ea_resident

[Install]
WantedBy=sysinit.target
EOF
    chmod 644 "$UNIT"
}

write_api_deny(){
    install -d -o root -g root -m 755 /usr/local/libexec
    cat > "$API_SCRIPT" <<EOF
#!/bin/sh
# Written by deploy/enable-resident-netpolicy.sh: deny $RESIDENT tailscaled's
# local API. With --dir (the daemon unit's ExecStartPre=+, before the daemon
# makes its socket): an ACL entry on the socket's directory, and the same as
# its default ACL, so the socket made in it inherits it. Without (the path
# unit $API_UNIT.path, when a socket appears): the same entries where they
# are missing; it changes nothing when they are there, so its own change
# does not start it again and again.
if [ "\${1:-}" = --dir ]; then
    for d in $API_DIRS; do
        case "\$d" in /var/snap/*) [ -d /var/snap/tailscale ] || continue ;; esac
        mkdir -p "\$d"
        setfacl -m "u:$RESIDENT:-" "\$d"
        setfacl -d -m "u:$RESIDENT:-" "\$d"
    done
    exit 0
fi
for d in $API_DIRS; do
    [ -d "\$d" ] || continue
    getfacl -cp "\$d" 2>/dev/null | grep -qx "user:$RESIDENT:---" || setfacl -m "u:$RESIDENT:-" "\$d"
    getfacl -cp "\$d" 2>/dev/null | grep -qx "default:user:$RESIDENT:---" \
        || setfacl -d -m "u:$RESIDENT:-" "\$d"
done
for s in $API_SOCKETS; do
    [ -S "\$s" ] || continue
    getfacl -cp "\$s" 2>/dev/null | grep -qx "user:$RESIDENT:---" && continue
    setfacl -m "u:$RESIDENT:-" "\$s"
done
exit 0
EOF
    chown root:root "$API_SCRIPT"
    chmod 755 "$API_SCRIPT"
    local u
    for u in $API_DAEMONS; do
        install -d -o root -g root -m 755 "$UNIT_DIR/$u.d"
        cat > "$UNIT_DIR/$u.d/$API_DROPIN.tmp" <<EOF
# Written by deploy/enable-resident-netpolicy.sh: before tailscaled makes its
# socket, deny $RESIDENT the socket's directory (tailscaled's local API).
[Service]
ExecStartPre=+$API_SCRIPT --dir
EOF
        chmod 644 "$UNIT_DIR/$u.d/$API_DROPIN.tmp"
        if cmp -s "$UNIT_DIR/$u.d/$API_DROPIN.tmp" "$UNIT_DIR/$u.d/$API_DROPIN"; then
            rm -f "$UNIT_DIR/$u.d/$API_DROPIN.tmp"   # unchanged: its time stays the daemon's proof
        else
            mv -f "$UNIT_DIR/$u.d/$API_DROPIN.tmp" "$UNIT_DIR/$u.d/$API_DROPIN"
        fi
    done
    cat > "$UNIT_DIR/$API_UNIT.service" <<EOF
[Unit]
Description=Deny $RESIDENT tailscaled's local API (ACL entries on its socket and directory)
After=tailscaled.service snap.tailscale.tailscaled.service

[Service]
Type=oneshot
ExecStart=$API_SCRIPT

[Install]
WantedBy=multi-user.target
EOF
    cat > "$UNIT_DIR/$API_UNIT.path" <<EOF
[Unit]
Description=Deny $RESIDENT tailscaled's local API again when tailscaled makes a new socket

[Path]
PathChanged=/run/tailscale/tailscaled.sock
PathChanged=/var/snap/tailscale/common/socket/tailscaled.sock
Unit=$API_UNIT.service

[Install]
WantedBy=paths.target
EOF
    chmod 644 "$UNIT_DIR/$API_UNIT.service" "$UNIT_DIR/$API_UNIT.path"
}

# 0 when the daemon unit $1 runs and started before its drop-in $2 last
# changed: a connection from before the deny may still be open.
api_restart_needed(){
    local started
    systemctl is-active --quiet "$1" || return 1
    started="$(systemctl show -p ExecMainStartTimestampMonotonic --value "$1" 2>/dev/null || true)"
    "$PY" -I -c 'import os, sys, time
s = int(sys.argv[1] or 0) / 1e6
m = os.stat(sys.argv[2]).st_mtime - (time.time() - time.monotonic())
sys.exit(0 if s <= m else 1)' "${started:-0}" "$2"
}

deny_local_api(){
    API_RESTART=""
    if ! command -v setfacl >/dev/null || ! command -v getfacl >/dev/null; then
        say "WARNING: setfacl is missing (apt install acl), so tailscaled's local API stays open" \
            "to $RESIDENT; install it and run this again" >&2
        return 0
    fi
    write_api_deny
    systemctl daemon-reload
    systemctl enable "$API_UNIT.service" >/dev/null
    systemctl enable --now "$API_UNIT.path" >/dev/null
    systemctl start "$API_UNIT.service"
    local s d u
    for d in $API_DIRS; do
        [ -d "$d" ] || continue
        getfacl -cp "$d" 2>/dev/null | grep -qx "user:$RESIDENT:---" \
            || die "the ACL entry for $RESIDENT is not on $d"
        say "  $d: $RESIDENT denied"
    done
    for s in $API_SOCKETS; do
        [ -S "$s" ] || continue
        getfacl -cp "$s" 2>/dev/null | grep -qx "user:$RESIDENT:---" \
            || die "the ACL entry for $RESIDENT is not on $s"
        say "  $s: $RESIDENT denied"
    done
    for u in $API_DAEMONS; do
        if api_restart_needed "$u" "$UNIT_DIR/$u.d/$API_DROPIN"; then
            API_RESTART="${API_RESTART:+$API_RESTART }$u"
        fi
    done
}

# The one daemon restart the deny needs, last of all and without waiting
# for it: run over the tailnet, the step must not hang on the tailnet it
# drops for a few seconds.
restart_daemon(){
    local u
    for u in $API_RESTART; do
        say "restarting $u now so no connection from before the deny stays open: the tailnet" \
            "drops for a few seconds (an SSH session over it may pause; the restart goes on)"
        systemctl --no-block restart "$u" || say "WARNING: could not restart $u; restart it by hand" >&2
    done
}

enable(){
    need_root
    trusted_repo
    local nft
    nft="$(nft_bin)"
    command -v systemctl >/dev/null || die "systemd is required for the boot-time unit"
    say "resident=$RESIDENT (uid $(id -u "$RESIDENT"))  rules=$RULES  unit=$UNIT_NAME"

    say "1/5  render and check the rules"
    TMP="$(mktemp)"
    policy render > "$TMP" || die "rendering failed; nothing changed"
    "$nft" -c -f "$TMP" || die "nft refused the rendered rules; nothing changed"
    sed -n 's/^# \{1,3\}\(dns\|decks\|gateway\|answer\) /  allow \1 /p' "$TMP"

    say "2/5  install $RULES"
    install -d -o root -g root -m 755 "$RULES_DIR"
    install -o root -g root -m 644 "$TMP" "$RULES"

    say "3/5  load it now and at every boot ($UNIT_NAME)"
    write_unit "$nft"
    systemctl daemon-reload
    systemctl enable "$UNIT_NAME" >/dev/null
    # A reload replaces the table in one transaction; a restart would stop
    # (delete the table) before it starts again.
    if systemctl is-active --quiet "$UNIT_NAME"; then
        systemctl reload "$UNIT_NAME"
    else
        systemctl start "$UNIT_NAME"
    fi
    "$nft" list table inet ea_resident >/dev/null || die "the table is not loaded; see journalctl -u $UNIT_NAME"

    say "4/5  deny $RESIDENT tailscaled's local API, now and at each daemon start ($API_UNIT)"
    deny_local_api

    say "5/5  probe as $RESIDENT (a connect per target, no bytes sent; one resolver query)"
    if policy probe | sed 's/^/  /'; then
        say "done. $RESIDENT reaches the internet and its allowlist; this host and local networks refuse it."
        say "the daily boundary audit (scripts/boundary-audit.py) checks it from now on."
        say "status: sudo bash $0 --status    rollback: sudo bash $0 --rollback"
        restart_daemon
    else
        say "WARNING: a probe failed (above). The table is loaded. If the EA's own needs are refused," >&2
        say "  roll back with: sudo bash $0 --rollback" >&2
        restart_daemon
        exit 1
    fi
}

status(){
    need_root --status
    trusted_repo
    echo "== unit =="
    echo "  $UNIT_NAME: $(systemctl is-enabled "$UNIT_NAME" 2>/dev/null || true)," \
         "$(systemctl is-active "$UNIT_NAME" 2>/dev/null || true)"
    echo "== table (counters) =="
    if nft list chain inet ea_resident resident >/dev/null 2>&1; then
        nft list chain inet ea_resident resident | sed 's/^/  /'
    else
        echo "  not loaded"
    fi
    echo "== rules file =="
    if [ -f "$RULES" ]; then
        stat -c '  %n  %U:%G %a  %y' "$RULES"
        policy drift --file "$RULES" | sed 's/^/  /' || true
    else
        echo "  $RULES missing"
    fi
    echo "== probes as $RESIDENT =="
    policy probe | sed 's/^/  /' || true
    echo "== tailscaled's local API =="
    echo "  $API_UNIT.path: $(systemctl is-enabled "$API_UNIT.path" 2>/dev/null || true)," \
         "$(systemctl is-active "$API_UNIT.path" 2>/dev/null || true)"
    local s u
    for u in $API_DAEMONS; do
        [ -f "$UNIT_DIR/$u.d/$API_DROPIN" ] || continue
        if api_restart_needed "$u" "$UNIT_DIR/$u.d/$API_DROPIN"; then
            echo "  $u: started before the deny; run this script again (it restarts the daemon)"
        else
            echo "  $u: the drop-in denies $RESIDENT before each start"
        fi
    done
    for s in $API_DIRS $API_SOCKETS; do
        [ -e "$s" ] || continue
        if getfacl -cp "$s" 2>/dev/null | grep -qx "user:$RESIDENT:---"; then
            echo "  $s: $RESIDENT denied"
        else
            echo "  $s: open to $RESIDENT (run this script to deny it)"
        fi
    done
    echo "== recent refusals (kernel log) =="
    journalctl -k -q --no-pager -g 'ea-resident refused' -n 10 2>/dev/null | sed 's/^/  /' || true
}

rollback(){
    need_root --rollback
    say "rolling back the resident's network policy"
    systemctl disable --now "$UNIT_NAME" >/dev/null 2>&1 || true
    if command -v nft >/dev/null && nft list table inet ea_resident >/dev/null 2>&1; then
        nft delete table inet ea_resident
    fi
    rm -f "$UNIT" "$RULES"
    rmdir "$RULES_DIR" 2>/dev/null || true
    systemctl disable --now "$API_UNIT.path" "$API_UNIT.service" >/dev/null 2>&1 || true
    rm -f "$UNIT_DIR/$API_UNIT.path" "$UNIT_DIR/$API_UNIT.service" "$API_SCRIPT"
    local s u
    for u in $API_DAEMONS; do
        rm -f "$UNIT_DIR/$u.d/$API_DROPIN"
        rmdir "$UNIT_DIR/$u.d" 2>/dev/null || true
    done
    for s in $API_SOCKETS $API_DIRS; do
        [ -e "$s" ] && command -v setfacl >/dev/null && setfacl -x "u:$RESIDENT" "$s" 2>/dev/null || true
        [ -d "$s" ] && command -v setfacl >/dev/null && setfacl -d -x "u:$RESIDENT" "$s" 2>/dev/null || true
    done
    systemctl daemon-reload
    if command -v nft >/dev/null && nft list table inet ea_resident >/dev/null 2>&1; then
        die "the table inet ea_resident is still loaded"
    fi
    say "done: the table, the unit, $RULES and the local API deny are gone; $RESIDENT's" \
        "connections are as before."
}

AUDIT_AFTER=""
case "${1:-}" in
    ""|--enable) AUDIT_AFTER=1; enable ;;
    --status)    status ;;
    --rollback)  AUDIT_AFTER=1; rollback ;;
    --print)     shift; [ "$(id -u)" -ne 0 ] || trusted_repo; policy render "$@" ;;
    *) echo "usage: sudo bash $0 [--enable|--status|--rollback] | bash $0 --print [--facts FILE]" >&2; exit 2 ;;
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
