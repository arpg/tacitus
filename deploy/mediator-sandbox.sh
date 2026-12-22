# mediator-sandbox.sh: the systemd sandbox of ea-mail-mediator.service.
# Sourced, not run: deploy/enable-mail-mediation.sh puts these lines in the
# unit it writes, and deploy/harden-permissions.sh in the drop-in that
# points the unit at /opt, so both carry the same sandbox.
#
#     mediator_sandbox_dirs <owner> <owner home>     # create the write roots
#     mediator_sandbox <owner home> <ea-bot home>    # print the [Service] lines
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
#     there as code, environment, settings or gate state (PRIVATE_READONLY,
#     each a read-only mount, so it can be neither written, replaced nor
#     removed): the services' env files, the chat settings, the plugin lock
#     and its policy, the confirmation and button stores, the web
#     chat's store and keys. A name in the list that does not exist yet is
#     skipped, and the mediator could create it;
#   * the mediator's staging root;
#   * sudo's own state directories, written by the setuid sudo only.
# The owner's credential stores (HIDDEN: ~/.ssh, ~/.gnupg, cloud and
# developer tool logins, browser profiles, the keyring, the owner's own
# Claude login) are hidden.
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

mediator_sandbox() {
    cat <<EOF
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=$2 /tmp $1/.ea-private $1/.ea-mediator-staging
ReadWritePaths=-/run/sudo -/run/sudo-rs -/var/lib/sudo
ReadOnlyPaths=$(_sandbox_paths "$1/.ea-private" "$PRIVATE_READONLY")
InaccessiblePaths=$(_sandbox_paths "$1" "$HIDDEN")
EOF
}
