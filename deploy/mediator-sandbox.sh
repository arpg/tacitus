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
#     mediator_apparmor_profile <owner home>         # print the AppArmor profile
#
# The mediator runs as the owner and holds the mail tokens, so a fault in it,
# or in a tool it runs, reaches whatever the owner may write. The sandbox
# makes the whole file system read-only except:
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
#     a host with AppArmor 4 or later. It refuses a write, a new file, a
#     rename onto or away, a removal and a hard link at each name by its
#     path, so a rewrite, a name made later and a path through another
#     process's /proc entry change nothing. It hides HIDDEN the same way.
#     Everything else it allows, as an unconfined process, except leaving
#     the profile, loading policy and making a user namespace. Where the
#     profile cannot load, the unit keeps the mounts alone, and the boundary
#     audit and the doctor say so (preprocessor/mediator_guard.py).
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
# object of the owner when the unit stops. ProtectProc= stays off: the deck
# route check reads the resident's listener in /proc.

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
# Under the owner's home: credential stores.
HIDDEN=".ssh .gnupg .aws .azure .config/gcloud .config/gh .config/op .docker .kube .netrc .git-credentials
.npmrc .pypirc .claude .claude.json .mozilla .config/google-chrome .config/chromium .config/BraveSoftware
.local/share/keyrings .password-store"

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

# The third argument, when given, names the AppArmor profile in the unit;
# without it the line clears any profile an earlier unit file named, so a
# drop-in written where the profile did not load never points the unit at
# one the kernel lacks (the unit would not start).
mediator_sandbox() {
    cat <<EOF
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=$2 /tmp $1/.ea-private $1/.ea-mediator-staging
ReadWritePaths=-/run/sudo -/run/sudo-rs -/var/lib/sudo
ReadOnlyPaths=$(_sandbox_paths "$1/.ea-private" "$PRIVATE_READONLY")
InaccessiblePaths=$(_sandbox_paths "$1" "$HIDDEN")
AppArmorProfile=${3:+$MEDIATOR_AA_NAME}
EOF
}

MEDIATOR_AA_NAME=ea-mail-mediator
MEDIATOR_AA_FILE=/etc/apparmor.d/ea-mail-mediator

# _aa_rules <base> <word list> <permissions>: a deny rule for each word under
# base that covers the name, a directory of that name and all under it.
_aa_rules() {
    local w
    for w in $2; do printf '  deny "%s/%s{,/,/**}" %s,\n' "$1" "$w" "$3"; done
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
mediator_apparmor_profile() {
    local priv="$1/.ea-private"
    cat <<EOF
# The mail mediator's AppArmor profile. deploy/harden-permissions.sh and
# deploy/enable-mail-mediation.sh write it from deploy/mediator-sandbox.sh,
# which says why each rule is here. Do not edit; run the step again.
abi <abi/4.0>,

profile $MEDIATOR_AA_NAME flags=(attach_disconnected) {
  # What an unconfined process may do,
  allow all,
  # except leave this profile, load or change policy, or change what is
  # mounted where (in a user namespace of its own or any other way).
  deny change_profile,
  deny capability mac_admin,
  deny capability mac_override,
  deny userns,
  deny mount,
  deny remount,
  deny umount,
  deny pivot_root,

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

# mediator_apparmor_install <owner home>: as root, write the profile and load
# it. Returns 0 when the kernel holds it, else 1 with the reason; a profile
# that cannot be enforced is removed, so the boot does not try it and no
# unit names it. Needs AppArmor 4 or later (the all rule) and a home whose
# path a profile carries plainly.
mediator_apparmor_install() {
    local home="$1" tmp="" why=""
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
        mediator_apparmor_profile "$home" > "$tmp"
        if ! apparmor_parser --skip-kernel-load --skip-cache --quiet "$tmp" >/dev/null 2>&1; then
            why="this host's AppArmor ($(apparmor_parser --version 2>/dev/null | head -1)) does not take the profile; it needs 4.0 or later"
        elif ! install -m 644 -o root -g root "$tmp" "$MEDIATOR_AA_FILE" \
                || ! apparmor_parser --replace --write-cache --quiet "$MEDIATOR_AA_FILE" >/dev/null 2>&1; then
            why="the profile did not load: apparmor_parser --replace $MEDIATOR_AA_FILE"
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
    echo "  the mediator's AppArmor profile: $MEDIATOR_AA_FILE, loaded (its owner files stay read-only by path)"
    return 0
}
