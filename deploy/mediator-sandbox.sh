# mediator-sandbox.sh: the systemd sandbox of ea-mail-mediator.service.
# Sourced, not run: deploy/enable-mail-mediation.sh puts these lines in the
# unit it writes, and deploy/harden-permissions.sh in the drop-in that
# points the unit at /opt, so both carry the same sandbox.
#
#     mediator_sandbox_dirs <owner> <owner home>     # create the write roots
#     mediator_apparmor_install <owner home>         # as root: write and load the
#                                                    # AppArmor profile; 0 when loaded
#     mediator_sandbox <owner home> <ea-bot home> [apparmor]
#                                                    # print the [Service] lines
#     mediator_sandbox_report [apparmor]             # print what this host's unit
#                                                    # holds and what it does not
#     mediator_apparmor_profile <owner home> [abi]   # print the AppArmor profile
#                                                    # (abi 4.0, or 3.0)
#
# The mediator runs as the owner and holds the mail tokens, so a fault in it,
# or in a tool it runs, reaches whatever the owner may write. The sandbox
# makes the file system read-only, as the mediator's own mounts show it,
# except:
#   * the resident's home: the request queue, the token files, and every
#     root a mediated file may be delivered to. The resident owns all of it
#     already. Its home is named, not a directory inside it, because systemd
#     follows a symlink in ReadWritePaths= and /home/ea-bot is the one entry
#     there the resident cannot replace with one;
#   * /tmp, an allowed root the resident shares with the mediator;
#   * the owner-private directory (logs, plugin state, the remote writer's
#     store), but not what an owner process outside the sandbox loads from
#     there as code, environment, settings or gate state (PRIVATE_READONLY):
#     the services' env files, the chat settings, the plugin lock and its
#     policy, the confirmation and button stores, the web chat's store and
#     keys. See "Two guards" below;
#   * the mediator's staging root;
#   * sudo's own state directories, written by the setuid sudo only.
# The owner's credential stores (HIDDEN: ~/.ssh, ~/.gnupg, cloud and
# developer tool logins, browser profiles, the keyring, the owner's own
# Claude login) are hidden.
#
# Two guards keep the PRIVATE_READONLY names read-only to the mediator:
#   * a read-only mount of each (ReadOnlyPaths=), on every host. A mount
#     sits on the file it was made on. Owner processes rewrite these files by
#     rename (owner_trust.write_owner_file), and a rename over a file drops
#     every mount on it in every mount namespace (the kernel's vfs_rename
#     calls detach_mounts on the target), so after the first rewrite the
#     new file is writable to the mediator until the unit restarts (#925).
#     A name that does not exist when the unit starts gets no mount at all;
#   * an AppArmor profile (ea-mail-mediator, mediator_apparmor_profile), on
#     a host with AppArmor 3 or later. It refuses a write, a new file, a
#     rename onto or away, a removal and a hard link at each name by its
#     path, so a rewrite, a name made later and a path through another
#     process's /proc entry change nothing. It hides HIDDEN the same way.
#     Everything else it allows, as an unconfined process, except the ways
#     out below, leaving the profile, loading policy and changing what is
#     mounted where. Where the profile cannot load (a host with no
#     AppArmor: Fedora, RHEL), the unit keeps the mounts alone. That is a
#     weaker level and nothing here makes it more (#942): the boundary
#     audit, the doctor and, through the audit, the status light say so
#     with the reason (preprocessor/mediator_guard.py).
#
# The mounts are the mediator's own, and it runs as the owner, so two ways
# lead past them to everything the owner may write (#941). Each is closed
# twice where the host allows:
#   * another owner process's /proc entry (its root and cwd links lead into
#     that process's mounts, where none of the sandbox's apply). The
#     profile refuses the mediator every look into another process (ptrace
#     read and trace: the kernel asks for one before it follows those
#     links or shows a process's memory, environment or open files).
#     PrivatePIDs=yes, on systemd 257 or later, gives the mediator a process
#     list of its own, so no other process has an entry there.
#     ProtectProc=invisible hides what other users run, on a unit without
#     the profile only: the kernel hides from a process every entry it may
#     not look into, so with the profile's refusal the mediator and the
#     programs it starts would not see one another in /proc either;
#   * the owner's session sockets: a read-only mount does not stop a
#     connect. /run/user (the user bus, the user's service manager, the
#     agents, the display) and /run/screen are hidden as whole folders,
#     which holds when a session's folder is made again; so are the display
#     sockets in /tmp and the owner's tmux folder when it exists at the
#     start. The profile refuses SESSION_SOCKETS by path, whenever made,
#     and the session bus as D-Bus names it. The display's cookie files
#     are in HIDDEN. A socket another program of the owner's opens under
#     /tmp or the home with a name not listed there still answers the
#     mediator, and so does a socket with an abstract address (the
#     display's). The profile has no rule on abstract addresses: each
#     kernel line mediates those its own way, and the sandbox-live job
#     could not show such a rule holding on all three pairs it runs.
# A host with neither the profile nor systemd 257 keeps the /proc way open.
#
# NoNewPrivileges= stays off: the copy of a resident-named file in and out of
# staging runs through `sudo -u ea-bot`, and no_new_privs stops sudo. The
# options that imply it for a unit with User= stay off for the same reason
# (SystemCallFilter=, SystemCallArchitectures=, RestrictAddressFamilies=,
# RestrictNamespaces=, PrivateDevices=, ProtectKernelModules=,
# ProtectKernelLogs=, ProtectClock=, MemoryDenyWriteExecute=,
# RestrictRealtime=, RestrictSUIDSGID=, LockPersonality=), and so do
# ProtectKernelTunables= and ProtectControlGroups=: the owner cannot write
# /proc/sys or the cgroup tree anyway, so they add nothing that is worth a
# risk to the sudo drop. PrivateTmp= stays
# off: /tmp is an allowed root, and a private /tmp would read and deliver
# files the resident never sees. RemoveIPC= stays off: it removes every IPC
# object of the owner when the unit stops. ProcSubset=pid stays off: the
# deck route check reads the resident's listener in /proc/net/tcp, which
# that option takes away (ProtectProc= and PrivatePIDs= leave it).
#
# With PrivatePIDs= the mediator is process 1 of its list. The kernel hands
# such a process only the signals it handles, so mail_mediator.py handles
# SIGTERM itself; without that a stop would wait for systemd's kill.

# Under the owner-private directory: what owner processes outside the
# sandbox trust. Never a file or folder the mediator itself writes: the plugin
# card tokens (plugin-card-tokens.json: the mediator's consume-token verb takes
# a one-time token out of it) and the owner plugins' folder (plugins/: an
# owner plugin's verbs and auth sources run in the mediator with the plugin's
# state directory, inside that folder, as their only writable place). The
# plugins' code stays guarded by the lock, which is read-only here and which
# every owner process checks each plugin's files against before it runs one. The macOS profile (deploy/macos/mediator-sandbox.sh) names
# the same, with a prefix for the plugin* and webchat* names.
PRIVATE_READONLY="bot.env secrets.env chat.json routing.json calendars.json profile.json policy.json
autonomy-tiers.json owner-rules.json privacy-rules.json remote-llm.json apply-host-confirmed.json
button-payloads.json draft-confirmations.json pending-confirmations.json tool-gateway.token
gate-passkey-origins.json plugins.lock.json plugins-policy.json plugins-staging plugin-backups
plugin-integrity-alerts.json webchat.sqlite webchat.sqlite-wal webchat.sqlite-shm
webchat-owner-ids.json webchat-pair.token webchat-vapid.json webchat-relay.json webchat-files
release-signing update"
# Under the owner's home: credential stores, and the display's cookies.
HIDDEN=".ssh .gnupg .aws .azure .config/gcloud .config/gh .config/op .docker .kube .netrc .git-credentials
.npmrc .pypirc .claude .claude.json .mozilla .config/google-chrome .config/chromium .config/BraveSoftware
.local/share/keyrings .password-store .Xauthority .ICEauthority"
# The owner's session sockets the profile refuses by path, one glob a line
# (AppArmor's: * within a name, ** across names). Terminal multiplexers,
# key agents, the display, the session bus and editors' servers: each takes
# commands or gives secrets to whoever connects as the owner.
SESSION_SOCKETS='/run/user/**
/run/screen/**
/tmp/tmux-*/**
/tmp/screens/**
/tmp/uscreens/**
/tmp/zellij-*/**
/tmp/ssh-*/**
/tmp/gpg-*/**
/tmp/keyring-*/**
/tmp/dbus-*
/tmp/.X11-unix/**
/tmp/.ICE-unix/**
/tmp/emacs[0-9]*/**
/tmp/nvim.*/**
/tmp/vscode-*.sock'
# Whole folders the unit hides by mount, on every host.
SESSION_HIDDEN="/run/user /run/screen /tmp/.X11-unix /tmp/.ICE-unix"
# PrivatePIDs= came with this systemd.
PRIVATE_PIDS_SINCE=257

mediator_sandbox_dirs() {
    install -d -o "$1" -g "$(id -gn "$1")" -m 700 "$2/.ea-private" "$2/.ea-mediator-staging"
}

# _sandbox_paths <base> <word list>: each word under base, with systemd's
# "-" (a path that does not exist is skipped).
_sandbox_paths() {
    local w out=""
    for w in $2; do out="$out -$1/$w"; done
    printf '%s' "${out# }"
}

# The installed systemd's version as a number, 0 when there is none to ask.
# MEDIATOR_SYSTEMD_VERSION stands in for it (the tests).
mediator_systemd_version() {
    local v="${MEDIATOR_SYSTEMD_VERSION:-}"
    [ -n "$v" ] || v="$(systemctl --version 2>/dev/null | awk 'NR==1{print $2}')"
    v="${v%%[!0-9]*}"
    printf '%s' "${v:-0}"
}

mediator_private_pids() { [ "$(mediator_systemd_version)" -ge "$PRIVATE_PIDS_SINCE" ]; }

# The owner's tmux folder, named by the uid that owns the home; nothing
# when the home is not there to ask.
_tmux_dir() {
    local uid
    uid="$(stat -c %u "$1" 2>/dev/null)" || return 0
    case "$uid" in ''|*[!0-9]*) return 0 ;; esac
    printf ' -/tmp/tmux-%s' "$uid"
}

# The third argument, when given, names the AppArmor profile in the unit;
# without it the line clears any profile an earlier unit file named, so a
# drop-in written where the profile did not load never points the unit at
# one the kernel lacks (the unit would not start). PrivatePIDs= is written
# only for a systemd that knows it: an older one warns at every load of a
# line it does not know. ProtectProc= hides other users' processes only
# without the profile (the header says why); with it the line says
# "default", so the drop-in undoes what a unit file written without the
# profile set.
mediator_sandbox() {
    local hidden="" w
    for w in $SESSION_HIDDEN; do hidden="$hidden -$w"; done
    cat <<EOF
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=$2 /tmp $1/.ea-private $1/.ea-mediator-staging
ReadWritePaths=-/run/sudo -/run/sudo-rs -/var/lib/sudo
ReadOnlyPaths=$(_sandbox_paths "$1/.ea-private" "$PRIVATE_READONLY")
InaccessiblePaths=$(_sandbox_paths "$1" "$HIDDEN")
InaccessiblePaths=${hidden# }$(_tmux_dir "$1")
EOF
    if [ -n "${3:-}" ]; then echo "ProtectProc=default"; else echo "ProtectProc=invisible"; fi
    if mediator_private_pids; then echo "PrivatePIDs=yes"; fi
    echo "AppArmorProfile=${3:+$MEDIATOR_AA_NAME}"
}

# mediator_sandbox_report [apparmor]: what the unit written on this host
# holds of the two ways past its mounts, for the step's own output.
mediator_sandbox_report() {
    local v
    v="$(mediator_systemd_version)"
    if mediator_private_pids; then
        echo "  the mediator's process list: its own (PrivatePIDs=yes, systemd $v), so no other process's /proc entry is in it"
    elif [ -n "${1:-}" ]; then
        echo "  the mediator's process list: shared (systemd $v has no PrivatePIDs=, which came with $PRIVATE_PIDS_SINCE); its AppArmor profile refuses it a look into another process"
    else
        echo "  the mediator's process list: shared (systemd $v has no PrivatePIDs=, which came with $PRIVATE_PIDS_SINCE), and no AppArmor profile:"
        echo "  another process of yours stays reachable to it through /proc. The doctor and the boundary audit say so."
    fi
    if [ -n "${1:-}" ]; then
        echo "  your session's sockets: /run/user hidden; the profile refuses the agent, multiplexer, display and bus sockets it lists by path (not one with an abstract address)"
    else
        echo "  your session's sockets: /run/user hidden; a socket in /tmp made after the mediator starts (an ssh agent, a new tmux) answers it"
    fi
}

MEDIATOR_AA_NAME=ea-mail-mediator
MEDIATOR_AA_FILE=/etc/apparmor.d/ea-mail-mediator
# The profile's two forms, the newer first (mediator_apparmor_profile).
MEDIATOR_AA_ABIS="4.0 3.0"

# _aa_rules <base> <word list> <permissions>: a deny rule for each word under
# base that covers the name, a directory of that name and all under it.
_aa_rules() {
    local w
    for w in $2; do printf '  deny "%s/%s{,/,/**}" %s,\n' "$1" "$w" "$3"; done
}

# _aa_lines <list, one a line> <format>: the format once for each entry.
_aa_lines() {
    local w
    printf '%s\n' "$1" | while IFS= read -r w; do
        [ -n "$w" ] || continue
        # shellcheck disable=SC2059
        printf "$2" "$w"
    done
}

# The profile allows what an unconfined process may do and denies what the
# mediator must not. The denials of a namespace change matter as much as
# the path rules: a path rule matches the path a process names, so a
# process that could bind-mount the owner-private directory somewhere else
# (in a user namespace of its own) would reach the files under a name no
# rule covers. attach_disconnected names a file reached through another
# mount namespace (another process's /proc/<pid>/root) by its path there,
# so the rules cover that way in too, and memfd and other files with no
# path keep working as they do unconfined.
#
# Two forms carry the same denials. AppArmor 4 has one rule for all an
# unconfined process may do and one for a user namespace. AppArmor 3
# (Ubuntu 22.04, Debian 12) has neither: its form lists the classes that
# parser knows, and where the newer one refuses a user namespace it refuses
# the capability every change of mounts needs, in a namespace of the
# process's own as much as on the host. sudo, the one program here that
# runs as root, changes no mount.
mediator_apparmor_profile() {
    local priv="$1/.ea-private" abi="${2:-4.0}" base userns
    if [ "$abi" = 3.0 ]; then
        base='  # What an unconfined process may do, class by class (this AppArmor has
  # no one rule for it); being looked into, never looking,
  capability,
  network,
  file,
  signal,
  dbus,
  unix,
  ptrace (readby, tracedby),'
        userns='  deny capability sys_admin,'
    else
        base='  # What an unconfined process may do,
  allow all,'
        userns='  deny userns,'
    fi
    cat <<EOF
# The mail mediator's AppArmor profile. deploy/harden-permissions.sh and
# deploy/enable-mail-mediation.sh write it from deploy/mediator-sandbox.sh,
# which says why each rule is here. Do not edit; run the step again.
abi <abi/$abi>,

profile $MEDIATOR_AA_NAME flags=(attach_disconnected) {
$base
  # except leave this profile, load or change policy, or change what is
  # mounted where (in a user namespace of its own or any other way).
  deny change_profile,
  deny capability mac_admin,
  deny capability mac_override,
$userns
  deny mount,
  deny remount,
  deny umount,
  deny pivot_root,

  # No look into another process: its /proc root and cwd links lead out of
  # the mediator's mounts, and its memory and environment hold secrets.
  # Others may still look at the mediator (the boundary audit does).
  deny ptrace (read, trace),

  # The owner's session: no connect to its sockets by path, or as the
  # session bus.
$(_aa_lines "$SESSION_SOCKETS" '  deny "%s" rw,\n')
  deny dbus bus=session,

  # The owner-private directory itself stays where it is.
  deny "$priv/" w,
  # What owner processes outside the sandbox trust: no write, new file,
  # rename onto or away, removal or hard link, by whatever path.
$(_aa_rules "$priv" "$PRIVATE_READONLY" wl)

  # The owner's credential stores: neither read nor written.
$(_aa_rules "$1" "$HIDDEN" rwl)
}
EOF
}

# mediator_apparmor_enforced <label>: 0 when a process's AppArmor label (its
# /proc/<pid>/attr/current) is the profile in enforce mode, alone or in a
# stack ("ea-mail-mediator//&unconfined (enforce)", as systemd on a GitHub
# runner shows it). preprocessor/mediator_guard.py enforced() reads it alike.
mediator_apparmor_enforced() {
    local name="${1% (enforce)}"
    [ "$name" != "$1" ] || return 1
    case "//&$name//&" in *"//&$MEDIATOR_AA_NAME//&"*) return 0 ;; esac
    return 1
}

# mediator_apparmor_serves: 0 when a process under the loaded profile can
# make a unix socket and a socket pair and connect to a socket at a path,
# which the mediator's work needs (sudo's log, the name lookup, the route
# check's call to tailscaled). A parser
# and a kernel of different ages do not always agree on what a rule
# covers: on one pair the sandbox-live job runs (AppArmor 4.0 under a
# kernel two releases newer) the form with the one rule for all refuses
# every unix socket, and the form that lists the classes does not. So the
# step asks, form by form. With no aa-exec or python3 to ask with, it takes
# the form as loaded.
mediator_apparmor_serves() {
    command -v aa-exec >/dev/null 2>&1 || return 0
    [ -x /usr/bin/python3 ] || return 0
    aa-exec -p "$MEDIATOR_AA_NAME" -- /usr/bin/python3 -I -c '
import os, shutil, socket, tempfile
a, b = socket.socketpair()
a.close(); b.close()
d = tempfile.mkdtemp(prefix="ea-mediator-check-", dir="/run")
try:
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(d + "/s")
    listener.listen(1)
    caller = socket.socket(socket.AF_UNIX)
    caller.connect(d + "/s")
    caller.close(); listener.close()
finally:
    shutil.rmtree(d, ignore_errors=True)
' >/dev/null 2>&1
}

# mediator_apparmor_install <owner home>: as root, write the profile and load
# it, in the first form this host's parser takes and under which a process
# can still make a unix socket (mediator_apparmor_serves). Returns 0 when
# the kernel holds it, else 1 with the reason; a profile that cannot be
# enforced is removed, so the boot does not try it and no unit names it.
# Needs AppArmor 3 or later and a home whose path a profile carries plainly.
mediator_apparmor_install() {
    local home="$1" tmp="" why="" abi="" took="" parsed="" refused=""
    if [ "$(cat /sys/module/apparmor/parameters/enabled 2>/dev/null)" != Y ]; then
        why="AppArmor is not enabled on this host"
    elif ! command -v apparmor_parser >/dev/null 2>&1; then
        why="apparmor_parser is not installed (the apparmor package)"
    else
        case "$home" in
            /*[!A-Za-z0-9._/-]*|/) why="the home $home has a character a profile path does not carry plainly" ;;
            /*) ;;
            *) why="the home $home is not an absolute path" ;;
        esac
    fi
    [ -n "$why" ] || tmp="$(mktemp)" || why="mktemp failed"
    if [ -z "$why" ]; then
        for abi in $MEDIATOR_AA_ABIS; do
            mediator_apparmor_profile "$home" "$abi" > "$tmp"
            apparmor_parser --skip-kernel-load --skip-cache --quiet "$tmp" >/dev/null 2>&1 || continue
            parsed="$abi"
            if ! install -m 644 -o root -g root "$tmp" "$MEDIATOR_AA_FILE" \
                    || ! apparmor_parser --replace --write-cache --quiet "$MEDIATOR_AA_FILE" >/dev/null 2>&1; then
                why="the profile did not load: apparmor_parser --replace $MEDIATOR_AA_FILE"
                break
            fi
            if mediator_apparmor_serves; then
                took="$abi"
                break
            fi
            refused="$refused $abi"
        done
        if [ -z "$took" ] && [ -z "$why" ]; then
            if [ -z "$parsed" ]; then
                why="this host's AppArmor ($(apparmor_parser --version 2>/dev/null | head -1)) does not take the profile; it needs 3.0 or later"
            else
                why="under this host's AppArmor ($(apparmor_parser --version 2>/dev/null | head -1), kernel $(uname -r)) a process in the profile is refused a unix socket of its own, in the form for$refused"
            fi
        fi
        rm -f "$tmp"
    fi
    if [ -n "$why" ]; then
        if [ -e "$MEDIATOR_AA_FILE" ]; then
            apparmor_parser --remove "$MEDIATOR_AA_FILE" >/dev/null 2>&1 || true
            rm -f "$MEDIATOR_AA_FILE"
        fi
        echo "  the mediator's AppArmor profile: not used ($why)."
        echo "  Its owner files stay read-only by mount alone, which an owner process's rewrite of a file lifts until the mediator restarts."
        return 1
    fi
    echo "  the mediator's AppArmor profile: $MEDIATOR_AA_FILE, loaded in its form for AppArmor $took (its owner files stay read-only by path)"
    [ -z "$refused" ] || echo "  (under this kernel the form for$refused refuses a process a unix socket of its own, so it is not used)"
    return 0
}
