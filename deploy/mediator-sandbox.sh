# mediator-sandbox.sh: the systemd sandbox of ea-mail-mediator.service.
# Sourced, not run: deploy/enable-mail-mediation.sh puts these lines in the
# unit it writes, and deploy/harden-permissions.sh in the drop-in that
# points the unit at /opt, so both carry the same sandbox.
#
#     mediator_sandbox_dirs <owner> <owner home>     # create the write roots
#     mediator_apparmor_install <owner home>         # as root: write and load the
#                                                    # AppArmor profile; 0 when loaded
#     mediator_sandbox <owner home> <ea-bot home> [apparmor] [without]
#                                                    # print the [Service] lines
#     mediator_settle <unit state> [apparmor]        # after the restart: does the
#                                                    # mediator answer, and if not,
#                                                    # which line stops it
#     mediator_sandbox_report [apparmor]             # print what this host's unit
#                                                    # holds and what it does not
#     mediator_apparmor_profile <owner home> [abi] [name] [abstract|unheld|unusable|unanswered|unasked]
#                                                    # print the AppArmor profile
#                                                    # (abi 4.0, or 3.0; with the
#                                                    # rule on abstract addresses,
#                                                    # or the line that says why not)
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
#     the services' env files, the chat, mail account and update settings,
#     the plugin lock and its policy, the confirmation, button and card
#     stores, the record of the owner's words, the web chat's store and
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
#     and the input method's bus folder are in HIDDEN. A socket with an
#     abstract address has no path (the display's, which on many desktops
#     asks a local user for no cookie; an older session bus). The profile
#     refuses a connect and a datagram to every such address with one
#     rule, where this host's kernel holds it: each kernel line mediates
#     those its own way, so the root step asks (mediator_apparmor_serves)
#     and writes the rule only where a process under the profile is
#     refused such a connect and such a datagram and keeps the sockets its
#     work needs. A step that got no answer says so in the profile, and
#     the doctor and the boundary audit ask for the step again. The
#     mediator and the tools it runs use none. A socket another program of
#     the owner's opens under /tmp or the home with a name not listed
#     still answers the mediator. So the session is closed as far as the
#     lists and that rule reach, not as a class.
# A host with neither the profile nor systemd 257 keeps the /proc way open.
#
# What stays open, on every host (preprocessor/mediator_guard.py names it
# in its verdict, and mediator_sandbox_report in the step's output):
#   * /tmp is a write root the mediator shares with the resident, and the
#     mediator runs as the owner. A file or a socket of the owner's there,
#     under a name no list has, is as reachable to it as to any process of
#     the owner's. A /tmp of the mediator's own is not the answer here:
#     the programs it starts as the resident (a Codex turn's forwarded
#     verbs, a plugin's script, the browser tools) share the unit's mounts
#     and name files in the real /tmp themselves, and a mount is the same
#     for every account in the unit;
#   * a socket under the owner's home, or a root-acting daemon's socket a
#     group of the owner's opens, with a name no list has;
#   * without the profile: every socket with an abstract address, and a
#     socket made in /tmp after the unit starts.
#
# systemd's User= gives the mediator every group of the owner's, and a group
# can open a daemon that acts as root for whoever connects (a container or
# virtual machine manager's control socket). The mediator needs none, so
# DAEMON_SOCKETS are refused by the profile and DAEMON_HIDDEN hidden by
# mount. A mount on a socket goes when the daemon makes the socket again,
# so without the profile this holds until that daemon restarts.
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
# With PrivatePIDs= the unit's program is process 1 of its list. Such a
# process is handed every process whose parent ends first, and the kernel
# hands it only the signals it handles. mail_mediator.py therefore forks
# at its start (preprocessor/first_process.py): process 1 stays as a small
# first process that waits for whatever it is handed and passes a stop on,
# and the mediator runs as its child.

# Under the owner-private directory: what owner processes outside the
# sandbox trust. Never a file or folder the mediator itself writes: the plugin
# card tokens (plugin-card-tokens.json: the mediator's consume-token verb takes
# a one-time token out of it) and the owner plugins' folder (plugins/: an
# owner plugin's verbs and auth sources run in the mediator with the plugin's
# state directory, inside that folder, as their only writable place). The
# plugins' code stays guarded by the lock, which is read-only here and which
# every owner process checks each plugin's files against before it runs one.
# A new file an owner process reads as a setting, a record of the owner's
# word, a card's payload or work it carries on with goes in this list and in
# the macOS profile's (deploy/macos/mediator-sandbox.sh), which names the
# same, with a prefix for the webchat* names;
# tests/test_mediator_sandbox_macos.py compares the two.
# A list that grew reaches an install with the owner's next root step
# (deploy/harden-permissions.sh); until then the boundary audit and the
# doctor say the profile in place is from an older list.
PRIVATE_READONLY="bot.env secrets.env chat.json routing.json calendars.json profile.json policy.json
autonomy-tiers.json owner-rules.json privacy-rules.json privacy-rules-last.json remote-llm.json
apply-host-confirmed.json
button-payloads.json draft-confirmations.json pending-confirmations.json tool-gateway.token
gate-passkey-origins.json plugins.lock.json plugins-policy.json plugins-staging plugin-backups
plugin-integrity-alerts.json webchat.sqlite webchat.sqlite-wal webchat.sqlite-shm
webchat-owner-ids.json webchat-pair.token webchat-vapid.json webchat-relay.json webchat-files
webchat-serve.sock release-signing update
identity.json closure-policy.json owner-decisions.jsonl
update.json accounts.json native-accounts.json brand.json claude.json claude-cli-cache.json
evals.json install-check-targets.json ledger-sync.json mcp.json outbound-hosts.json owner-rooms.json
pack-choice.json push.json models-set-up.json role-vocabulary.json signature.txt sites.json slack_webhooks.json
state-tidy.json transcripts.json antigravity-net.json codex-checked crontab-template.txt
gate-passkey-pending.json owner-staged.jsonl owner-typed-words.jsonl scheduled-send-rows.json
bot-inflight.json owner-runs.json checked-runs chat-cards.json letter-cards.json case-cards.json
close-proposal-batches.json
reply-queue-cards.json guestless-events.json event-claims google-signin outlook-signin hosted-signin
deploy-pending.json persistence-digest.json outbound-review-seen.json
failed-turns.json commute case-links.json transcript-watch.json transcript-posts.json
project-renames.json reply-turns.json item-threads.json home-notes.json
resident-pending.json resident-router.json instruction-looks.json preferences-digest-seen.json"
# webchat-serve.sock is the socket root's tailscale serve hands the owner's
# web chat requests to: whoever holds the name gets them. The profile's
# rule refuses a bind, a removal and a rename at it. Its mount goes each
# time the bot makes the socket again (preprocessor/mediator_guard.py reads
# whether one is on it).
# Under the owner's home: credential stores, the display's cookies and the
# input method's bus folder.
HIDDEN=".ssh .gnupg .aws .azure .config/gcloud .config/gh .config/op .docker .kube .netrc .git-credentials
.npmrc .pypirc .claude .claude.json .mozilla .config/google-chrome .config/chromium .config/BraveSoftware
.local/share/keyrings .password-store .Xauthority .ICEauthority .cache/ibus"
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
/tmp/vscode-*.sock
/tmp/codex-daemon-*/**'
# Whole folders the unit hides by mount, on every host.
SESSION_HIDDEN="/run/user /run/screen /tmp/.X11-unix /tmp/.ICE-unix"
# Control sockets of daemons that act as root for whoever connects, which a
# group of the owner's may open (container and virtual machine managers).
# The profile refuses these by path; the same form as SESSION_SOCKETS.
DAEMON_SOCKETS='/run/docker.sock
/run/docker/**
/run/containerd/**
/run/crio/**
/run/podman/**
/run/libvirt/**
/run/incus/**
/var/lib/incus/unix.socket*
/var/lib/lxd/unix.socket*
/var/snap/lxd/common/lxd{,-user}/unix.socket*'
# The same daemons' sockets and folders, hidden by mount on every host.
DAEMON_HIDDEN="/run/docker.sock /run/containerd /run/crio /run/podman /run/libvirt /run/incus
/var/lib/incus/unix.socket /var/lib/lxd/unix.socket /var/snap/lxd/common/lxd/unix.socket
/var/snap/lxd/common/lxd-user/unix.socket"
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
# profile set. The fourth argument leaves lines out, for mediator_settle's
# search for the line that stops a mediator: "pids" the process list of its
# own, "hide" the hidden session and daemon folders.
mediator_sandbox() {
    local hidden="" daemons="" w without=" ${4:-} "
    for w in $SESSION_HIDDEN; do hidden="$hidden -$w"; done
    for w in $DAEMON_HIDDEN; do daemons="$daemons -$w"; done
    cat <<EOF
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=$2 /tmp $1/.ea-private $1/.ea-mediator-staging
ReadWritePaths=-/run/sudo -/run/sudo-rs -/var/lib/sudo
ReadOnlyPaths=$(_sandbox_paths "$1/.ea-private" "$PRIVATE_READONLY")
InaccessiblePaths=$(_sandbox_paths "$1" "$HIDDEN")
EOF
    case "$without" in *" hide "*) ;; *)
        echo "InaccessiblePaths=${hidden# }$(_tmux_dir "$1")"
        echo "InaccessiblePaths=${daemons# }" ;;
    esac
    if [ -n "${3:-}" ]; then echo "ProtectProc=default"; else echo "ProtectProc=invisible"; fi
    case "$without" in *" pids "*) ;; *) if mediator_private_pids; then echo "PrivatePIDs=yes"; fi ;; esac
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
        if mediator_apparmor_abstract; then
            echo "  your session's sockets: /run/user hidden; the profile refuses the agent, multiplexer, display and bus sockets it lists by path, and a connect or a datagram to every socket with an abstract address"
        else
            echo "  your session's sockets: /run/user hidden; the profile refuses the agent, multiplexer, display and bus sockets it lists by path (not one with an abstract address)"
        fi
        echo "  container and virtual machine daemons' sockets (a group of yours may open them): hidden, and refused by the profile by path"
    else
        echo "  your session's sockets: /run/user hidden; a socket in /tmp made after the mediator starts (an ssh agent, a new tmux) answers it, and so does one with an abstract address"
        echo "  container and virtual machine daemons' sockets (a group of yours may open them): hidden until such a daemon makes its socket again"
    fi
    echo "  still open to the mediator on every host: a file or socket of yours in /tmp or your home, and a daemon's socket a group of yours opens, under a name the lists above do not have (/tmp is shared with the assistant's account)"
}

MEDIATOR_AA_NAME=ea-mail-mediator
MEDIATOR_AA_FILE=/etc/apparmor.d/ea-mail-mediator
# Where the root step leaves its reason when this host's AppArmor runs and
# the step still declines the profile for a cause another run does not
# change. Root's file, outside /etc/apparmor.d (the boot loads every file
# there as a profile): the owner's guard check reads it
# (preprocessor/mediator_guard.py), the mediator cannot write it.
MEDIATOR_AA_DECLINED=/etc/ea/mediator-apparmor.declined
# The profile's two forms, the newer first (mediator_apparmor_profile).
MEDIATOR_AA_ABIS="4.0 3.0"
# The rule on sockets with an abstract address, which either form carries
# where the root step found this host's kernel to hold it.
MEDIATOR_AA_ABSTRACT_RULE='audit deny unix (connect, send) peer=(addr="@**"),'
# The line a profile without that rule carries in its place, so the file
# says whether the root step asked this kernel: a profile with neither the
# rule nor one of these lines is from before the rule, and the next run of
# the step asks.
MEDIATOR_AA_ABSTRACT_UNHELD='# No rule on sockets with an abstract address: the root step asked, and under this kernel a process in the profile is not refused one.'
MEDIATOR_AA_ABSTRACT_UNUSABLE='# No rule on sockets with an abstract address: the root step asked, and the AppArmor of this host does not take the rule, or with it refuses a socket the mediator needs.'
MEDIATOR_AA_ABSTRACT_UNANSWERED='# No rule on sockets with an abstract address: the root step asked this kernel and got no answer. The next run of the step asks again.'
MEDIATOR_AA_ABSTRACT_UNASKED='# No rule on sockets with an abstract address: the root step had no aa-exec to ask this kernel with.'

# 0 when the profile file on disk carries that rule.
mediator_apparmor_abstract() { grep -qxF "  $MEDIATOR_AA_ABSTRACT_RULE" "$MEDIATOR_AA_FILE" 2>/dev/null; }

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
    local priv="$1/.ea-private" abi="${2:-4.0}" name="${3:-$MEDIATOR_AA_NAME}" base userns abstract=""
    case "${4:-}" in
        abstract) abstract="
  # A socket with an abstract address has no path (the display's, an older
  # session bus): no connect and no datagram to one. The mediator and its
  # tools use none. The kernel log names each refusal.
  $MEDIATOR_AA_ABSTRACT_RULE" ;;
        unheld) abstract="
  $MEDIATOR_AA_ABSTRACT_UNHELD" ;;
        unusable) abstract="
  $MEDIATOR_AA_ABSTRACT_UNUSABLE" ;;
        unanswered) abstract="
  $MEDIATOR_AA_ABSTRACT_UNANSWERED" ;;
        unasked) abstract="
  $MEDIATOR_AA_ABSTRACT_UNASKED" ;;
    esac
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

profile $name flags=(attach_disconnected) {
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
  deny dbus bus=session,$abstract

  # Daemons that act as root for whoever connects, which a group of the
  # owner's may open: no connect to their control sockets.
$(_aa_lines "$DAEMON_SOCKETS" '  deny "%s" rw,\n')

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

# The name a form of the profile is loaded under while the step asks
# whether it serves: the running mediator keeps the profile it has until a
# form is chosen, and a step that stops halfway leaves it as it was.
MEDIATOR_AA_TRIAL=ea-mail-mediator-check

# 0 when this host has what the step asks with.
mediator_apparmor_asks() { command -v aa-exec >/dev/null 2>&1 && [ -x /usr/bin/python3 ]; }

# mediator_apparmor_serves [profile name] [abstract]: under the loaded
# profile of that name, 0 when a process can make a unix socket and a
# socket pair, connect to a socket at a path and send a datagram to one,
# which the mediator's work needs (sudo's log, the name lookup, the route
# check's call to tailscaled), and is refused a look into another process
# (the root link of process 1, which root may read unless a profile
# refuses it). 1 when it is refused a socket, 3 when the look is allowed.
# With the second argument it also asks about the rule on abstract
# addresses: a listener outside the profile waits at two of them, one for
# a connect and one for a datagram, and the answer is 0 only when the
# process under the profile is refused both. 4 when one of them went
# through: this kernel does not hold the rule. 5, for either question,
# when it got no answer (the listener did not start, aa-exec did not
# start the try, a socket the work needs failed for a reason other than a
# refusal, or the try ended some other way), which says nothing of the
# kernel. When a socket the work needs failed that way, the errno is left
# in MEDIATOR_AA_NOANSWER ("errno <n>", else empty) for the caller: the
# same errno on a second run is a fact about this host
# (mediator_apparmor_install). The listener makes its own name from 128 random
# bits and hands it over in a file only root reads: abstract names are
# one space for every account on the host, so a name another account
# could guess is one it could take first. A parser and a kernel of
# different ages do not always agree on what a rule covers: on one pair the
# sandbox-live job runs (AppArmor 4.0 under a kernel two releases newer)
# the form with the one rule for all refuses every unix socket, and the
# form that lists the classes does not. So the step asks, form by form.
mediator_apparmor_serves() {
    local addr="" ready="" listener="" rc=0 i out=""
    MEDIATOR_AA_NOANSWER=""
    if [ -n "${2:-}" ]; then
        ready="$(mktemp)" || return 5
        /usr/bin/python3 -I -c '
import secrets, socket, sys, time
name = "ea-mediator-check-" + secrets.token_hex(16)
s = socket.socket(socket.AF_UNIX)
s.bind("\0" + name + "-s")
s.listen(4)
g = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
g.bind("\0" + name + "-g")
with open(sys.argv[1], "w") as f:
    f.write("@" + name + "\n")
time.sleep(180)
' "$ready" >/dev/null 2>&1 &
        listener=$!
        # The whole name, or nothing: 32 hex digits after the prefix.
        i=0
        while [ "$i" -lt 150 ]; do
            addr="$(head -n 1 "$ready" 2>/dev/null)"
            case "$addr" in @ea-mediator-check-????????????????????????????????) break ;; esac
            addr=""
            sleep 0.2
            i=$((i + 1))
        done
        if [ -z "$addr" ]; then
            kill "$listener" 2>/dev/null || true; wait "$listener" 2>/dev/null || true
            rm -f "$ready"
            return 5
        fi
    fi
    out="$(set -o pipefail; aa-exec -p "${1:-$MEDIATOR_AA_NAME}" -- /usr/bin/python3 -I -c '
import os, shutil, socket, sys, tempfile
try:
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
        box = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        box.bind(d + "/g")
        sender = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        sender.sendto(b"x", d + "/g")
        sender.close(); box.close()
    finally:
        shutil.rmtree(d, ignore_errors=True)
except PermissionError:
    sys.exit(1)
except OSError as e:
    print("errno", int(e.errno or 0))
    sys.exit(5)
if os.getpid() != 1 and os.geteuid() == 0:
    try:
        os.readlink("/proc/1/root")
    except OSError:
        pass
    else:
        sys.exit(3)
if len(sys.argv) > 1 and sys.argv[1]:
    name = "\0" + sys.argv[1][1:]
    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        outside = socket.socket(socket.AF_UNIX, kind)
        try:
            if kind == socket.SOCK_STREAM:
                outside.connect(name + "-s")
            else:
                outside.sendto(b"x", name + "-g")
        except PermissionError:
            continue
        except OSError:
            sys.exit(5)
        sys.exit(4)
' "$addr" 2>/dev/null | head -c 64)" || rc=$?
    if [ "$rc" = 5 ] && [[ "$out" =~ ^errno\ [1-9][0-9]{0,3}$ ]]; then
        MEDIATOR_AA_NOANSWER="$out"
    fi
    if [ -n "$listener" ]; then
        kill "$listener" 2>/dev/null || true; wait "$listener" 2>/dev/null || true
        rm -f "$ready"
    fi
    # Only the answers the try itself gives count; anything else (the try
    # did not start, a signal ended it) is no answer.
    case "$rc" in 0|1|3|4) ;; *) rc=5 ;; esac
    return "$rc"
}

# mediator_apparmor_asked <owner home>: one word for what this code's step
# asks of a host: the forms in their order, the profile text of each form
# with each line on abstract addresses, and the code that asks and decides.
# The step keeps it beside a reason it leaves, and the guard check makes it
# again from the code it runs (preprocessor/mediator_guard.py): a reason
# kept by a step that asked something else is no reason for this code, so
# the step is the fix again after an update that changes the profile or
# adds a form. Empty when it cannot be made.
mediator_apparmor_asked() {
    local abi kind
    command -v sha256sum >/dev/null 2>&1 || return 0
    {
        printf '%s\n' "$MEDIATOR_AA_ABIS"
        for abi in $MEDIATOR_AA_ABIS; do
            for kind in "" abstract unheld unusable unanswered unasked; do
                mediator_apparmor_profile "$1" "$abi" "" "$kind"
            done
        done
        declare -f mediator_apparmor_asks mediator_apparmor_serves mediator_apparmor_install
    } 2>/dev/null | sha256sum | cut -c 1-64
}

# _aa_asked_lines <owner home>: what a kept reason is tied to, one line
# each: the kernel, the parser, and what this code asks.
_aa_asked_lines() {
    printf 'kernel=%s\nparser=%s\nasked=%s\n' "$(uname -r | head -c 100)" \
        "$(apparmor_parser --version 2>/dev/null | head -n 1 | head -c 200)" "$(mediator_apparmor_asked "$1")"
}

# _aa_declined <reason> <owner home> [no answer]: keep the reason this
# host's AppArmor does not hold the profile in $MEDIATOR_AA_DECLINED, with
# the kernel and the parser that were asked and what was asked of them
# (_aa_asked_lines). With a third argument and no reason, keep only what
# the questions with no answer ended in (`noanswer=`, under an empty first
# line, which the guard check reads as no reason), for the next run to
# compare. With neither, take the file away. One line each, each cut by
# bytes so the whole stays within what the guard check reads, written
# whole by rename. A folder or file that cannot be written costs the step
# nothing: the guard check then names the step as before.
_aa_declined() {
    local dir
    if [ -z "$1" ] && [ -z "${3:-}" ]; then
        rm -f "$MEDIATOR_AA_DECLINED" 2>/dev/null || true
        return 0
    fi
    dir="$(dirname "$MEDIATOR_AA_DECLINED")"
    [ -d "$dir" ] || mkdir -m 755 "$dir" 2>/dev/null || return 0
    ( umask 022
      { printf '%s\n' "$(printf '%s' "$1" | tr -d '\n' | head -c 400)"
        _aa_asked_lines "${2:-}"
        [ -z "${3:-}" ] || printf 'noanswer=%s\n' "$(printf '%s' "$3" | tr -cd 'A-Za-z0-9.:; ' | head -c 150)"
      } > "$MEDIATOR_AA_DECLINED.new" ) 2>/dev/null \
        && mv -f "$MEDIATOR_AA_DECLINED.new" "$MEDIATOR_AA_DECLINED" 2>/dev/null || true
    return 0
}

# _aa_same_noanswer <owner home> <no answer>: the run before this one
# ended in the same questions with no answer, for the same errno each,
# under this kernel, this parser and this code. Only root's own regular
# file counts.
_aa_same_noanswer() {
    local line want
    [ -f "$MEDIATOR_AA_DECLINED" ] && [ ! -L "$MEDIATOR_AA_DECLINED" ] || return 1
    want="$(_aa_asked_lines "$1"; printf 'noanswer=%s\n' "$(printf '%s' "$2" | tr -cd 'A-Za-z0-9.:; ' | head -c 150)")"
    case "$want" in *"asked="$'\n'*) return 1 ;; esac
    while IFS= read -r line; do
        grep -Fxq -- "$line" "$MEDIATOR_AA_DECLINED" 2>/dev/null || return 1
    done <<< "$want"
    return 0
}

# mediator_apparmor_install <owner home>: as root, write the profile and load
# it, in the first form this host's parser takes and under which a process
# can still make a unix socket and is refused a look into another process
# (mediator_apparmor_serves, asked under the trial name). That form is then
# asked once more with the rule on abstract addresses, and carries the rule
# when a process under it is refused such a connect and such a datagram and
# keeps the rest. Otherwise the profile carries the line that says which
# answer the step got: the kernel does not hold the rule (a try went
# through), the rule cannot be used here (this parser does not take it, or
# with it a process loses a socket its work needs), or no answer.
# Returns 0 when the kernel holds it, else 1 with the reason; a profile
# that cannot be enforced is removed, so the boot does not try it and no
# unit names it. A reason another run on this host does not change (the
# parser takes no form, every form it takes got the kernel's answer and
# none serves, the home's path) is kept in $MEDIATOR_AA_DECLINED for the
# guard check; any other outcome takes that file away. A form whose
# question got no answer (mediator_apparmor_serves, 5) is not such a
# reason: the next run asks again. One case of no answer does stay: a
# socket the work needs that fails for the same errno, in the same forms,
# on two runs under one kernel, one parser and one code. The first of the
# two keeps what it saw and no reason; the second keeps the reason.
# Needs AppArmor 3 or later and a home whose path a profile carries plainly.
mediator_apparmor_install() {
    local home="$1" tmp="" why="" abi="" took="" parsed="" refused="" open="" silent="" untested="" rc=0 abstract=unusable stays="" errs="" seen=""
    if [ "$(cat /sys/module/apparmor/parameters/enabled 2>/dev/null)" != Y ]; then
        why="AppArmor is not enabled on this host"
    elif ! command -v apparmor_parser >/dev/null 2>&1; then
        why="apparmor_parser is not installed (the apparmor package)"
    else
        case "$home" in
            /*[!A-Za-z0-9._/-]*|/) why="the home $home has a character a profile path does not carry plainly"; stays=1 ;;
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
            if mediator_apparmor_asks; then
                mediator_apparmor_profile "$home" "$abi" "$MEDIATOR_AA_TRIAL" > "$tmp"
                if ! apparmor_parser --replace --skip-cache --quiet "$tmp" >/dev/null 2>&1; then
                    why="the profile did not load: apparmor_parser --replace, in its form for AppArmor $abi"
                    break
                fi
                rc=0
                mediator_apparmor_serves "$MEDIATOR_AA_TRIAL" || rc=$?
                apparmor_parser --remove "$tmp" >/dev/null 2>&1 || true
                case "$rc" in
                    0) ;;
                    3) open="$open $abi"; continue ;;
                    1) refused="$refused $abi"; continue ;;
                    *) silent="$silent $abi"; errs="$errs $abi:${MEDIATOR_AA_NOANSWER:-none}"; continue ;;
                esac
                # The same form with the rule on abstract addresses, when
                # this parser takes it and this kernel holds it.
                mediator_apparmor_profile "$home" "$abi" "$MEDIATOR_AA_TRIAL" abstract > "$tmp"
                if apparmor_parser --replace --skip-cache --quiet "$tmp" >/dev/null 2>&1; then
                    rc=0
                    mediator_apparmor_serves "$MEDIATOR_AA_TRIAL" abstract || rc=$?
                    apparmor_parser --remove "$tmp" >/dev/null 2>&1 || true
                    case "$rc" in
                        0) abstract=abstract ;;
                        4) abstract=unheld ;;
                        1|3) abstract=unusable ;;
                        *) abstract=unanswered ;;
                    esac
                fi
                mediator_apparmor_profile "$home" "$abi" "" "$abstract" > "$tmp"
            else
                untested=1
                abstract=unasked
                mediator_apparmor_profile "$home" "$abi" "" "$abstract" > "$tmp"
            fi
            if ! install -m 644 -o root -g root "$tmp" "$MEDIATOR_AA_FILE" \
                    || ! apparmor_parser --replace --write-cache --quiet "$MEDIATOR_AA_FILE" >/dev/null 2>&1; then
                why="the profile did not load: apparmor_parser --replace $MEDIATOR_AA_FILE"
                break
            fi
            took="$abi"
            break
        done
        if [ -z "$took" ] && [ -z "$why" ]; then
            if [ -z "$parsed" ]; then
                stays=1
                why="this host's AppArmor ($(apparmor_parser --version 2>/dev/null | head -1)) does not take the profile; it needs 3.0 or later"
            elif [ -n "$silent" ]; then
                # No answer is no reason that lasts: no reason is kept, and
                # the guard check goes on naming this step. Where each try
                # ended in an errno, the run keeps what it saw, and the
                # same on the next run is this host's reason.
                seen="${errs# };refused${refused};open${open}"
                case "$errs" in
                    *:none*) seen="" ;;
                esac
                if [ -n "$seen" ] && _aa_same_noanswer "$home" "$seen"; then
                    stays=1
                    why="under this host's AppArmor ($(apparmor_parser --version 2>/dev/null | head -1), kernel $(uname -r)) a socket the mediator's work needs fails in a process in the profile for a cause that is no refusal, the same on two runs of this step (${errs# })"
                else
                    why="the step got no answer to whether a process in the profile keeps a unix socket of its own, in the form for$silent (${errs# }: the try did not start or ended some way of its own); run this step again"
                fi
            else
                stays=1
                why="under this host's AppArmor ($(apparmor_parser --version 2>/dev/null | head -1), kernel $(uname -r)) a process in the profile"
                [ -z "$refused" ] || why="$why is refused a unix socket of its own, in the form for$refused"
                [ -z "$refused" ] || [ -z "$open" ] || why="$why, and"
                [ -z "$open" ] || why="$why is not refused a look into another process, in the form for$open"
            fi
        fi
        rm -f "$tmp"
    fi
    if [ -n "$why" ]; then
        if [ -e "$MEDIATOR_AA_FILE" ]; then
            apparmor_parser --remove "$MEDIATOR_AA_FILE" >/dev/null 2>&1 || true
            rm -f "$MEDIATOR_AA_FILE"
        fi
        _aa_declined "${stays:+$why}" "$home" "$seen"
        echo "  the mediator's AppArmor profile: not used ($why)."
        echo "  Its owner files stay read-only by mount alone, which an owner process's rewrite of a file lifts until the mediator restarts."
        [ -z "$stays" ] || echo "  Another run of this step on this host changes nothing; run it again after an AppArmor or kernel update."
        return 1
    fi
    _aa_declined "" "$home"
    echo "  the mediator's AppArmor profile: $MEDIATOR_AA_FILE, loaded in its form for AppArmor $took (its owner files stay read-only by path)"
    if [ "$abstract" = abstract ]; then
        echo "  with its rule on abstract addresses: a socket with no path (a display that asks a local user for no cookie) is refused"
    elif [ "$abstract" = unheld ]; then
        echo "  without its rule on abstract addresses: under this kernel a process in the profile is not refused such a socket, so one stays reachable"
    elif [ "$abstract" = unusable ]; then
        echo "  without its rule on abstract addresses: this host's AppArmor does not take the rule, or with it refuses a socket the mediator needs, so a socket with no path stays reachable"
    elif [ "$abstract" = unanswered ]; then
        echo "  without its rule on abstract addresses: the step got no answer from this kernel, so a socket with no path stays reachable. Run this step again; the doctor and the boundary audit warn until it has an answer"
    else
        echo "  without its rule on abstract addresses: nothing to ask this kernel with, so a socket with no path stays reachable (install aa-exec, the apparmor-utils package, and run this step again)"
    fi
    [ -z "$refused" ] || echo "  (under this kernel the form for$refused refuses a process a unix socket of its own, so it is not used)"
    [ -z "$open" ] || echo "  (under this kernel the form for$open does not refuse a look into another process, so it is not used)"
    [ -z "$silent" ] || echo "  (the step got no answer for the form for$silent, so it is not used; run this step again to ask once more)"
    [ -z "$untested" ] || echo "  (not tested: this host has no aa-exec or no /usr/bin/python3 to ask with whether a process under the profile keeps a unix socket; if mail stops, journalctl -k -g $MEDIATOR_AA_NAME shows what it refused)"
    return 0
}

# What a try of mediator_settle left out, in words.
_settle_left_out() {  # $1 = "apparmor" when the profile was wanted, $2 = the profile of the try, $3 = without
    local out=""
    if [ -n "$1" ] && [ -z "$2" ]; then out="the AppArmor profile"; fi
    case " $3 " in *" pids "*) out="${out:+$out, }PrivatePIDs=yes (a process list of its own)" ;; esac
    case " $3 " in *" hide "*) out="${out:+$out, }the hidden session and daemon folders (the last two InaccessiblePaths= lines)" ;; esac
    printf '%s' "$out"
}

# mediator_settle <the unit's state after the restart> [apparmor]: the
# mediator in its new sandbox must answer one harmless request through its
# queue and, where the unit names the profile, carry its label. When it
# does not, the lines a newer step added are left out in turn (the profile;
# the process list of its own; the hidden session and daemon folders; all
# of them) until it answers. It then keeps running that way, and this
# returns 1 and names what was left out, so the owner knows which line
# stopped it. When it answers no way, none of those lines is the cause and
# the whole sandbox stays on. The caller defines the three things it uses:
#     write_mediator_dropin <apparmor or empty> <without>   # the unit's lines
#     mediator_label                                        # its AppArmor label
#     mediator_answers                                      # 0 when it answers
mediator_settle() {
    local state="$1" aa="${2:-}" label tries="" try a w left
    label="$(mediator_label)"
    if [ "$state" = active ] && { [ -z "$aa" ] || mediator_apparmor_enforced "$label"; } && mediator_answers; then
        if [ -n "$aa" ]; then
            echo "  ea-mail-mediator guard: AppArmor profile $MEDIATOR_AA_NAME (enforce: $label); it answers a request"
        else
            echo "  ea-mail-mediator guard: read-only mounts alone (no AppArmor profile); it answers a request"
        fi
        return 0
    fi
    echo "  ea-mail-mediator did not run or answer in its sandbox (state ${state:-?}, label ${label:-none}); looking for the line that stops it" >&2
    [ -z "$aa" ] || tries="-:"
    if mediator_private_pids; then tries="$tries ${aa:--}:pids"; fi
    tries="$tries ${aa:--}:hide"
    if [ -n "$aa" ] || mediator_private_pids; then tries="$tries -:pids,hide"; fi
    for try in $tries; do
        a="${try%%:*}"; w="${try#*:}"; w="${w//,/ }"
        [ "$a" != - ] || a=""
        write_mediator_dropin "$a" "$w"
        systemctl daemon-reload
        systemctl restart ea-mail-mediator 2>/dev/null || true
        if [ -n "$a" ] && ! mediator_apparmor_enforced "$(mediator_label)"; then continue; fi
        mediator_answers || continue
        left="$(_settle_left_out "$aa" "$a" "$w")"
        echo "  it answers without: $left. It now runs that way, so that is what stopped it." >&2
        if [ -n "$aa" ] && [ -z "$a" ]; then
            echo "  Its owner files are read-only by mount alone. What the profile refused: journalctl -k -g $MEDIATOR_AA_NAME." >&2
        fi
        echo "  Report it with the doctor's --share output and: journalctl -u ea-mail-mediator -n 40." >&2
        return 1
    done
    echo "  it answers with none of the new lines left out either, so none of them is the cause; the whole sandbox stays on." >&2
    write_mediator_dropin "$aa" ""
    systemctl daemon-reload
    systemctl restart ea-mail-mediator 2>/dev/null || true
    return 1
}
