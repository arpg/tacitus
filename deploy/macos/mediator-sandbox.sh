# mediator-sandbox.sh: the mail mediator's sandbox on macOS.
# Sourced, not run: deploy/macos/install-services.sh writes what these
# functions print, root-owned, next to the launcher, and the mediator's
# LaunchDaemon starts it through the launcher with --sandbox, so
# /usr/bin/sandbox-exec confines the mediator and every tool it runs.
#
#     mediator_sandbox_profile <owner home> <ea-bot home> [<temp dir> <cache dir>]
#                                     # the mediator's profile (ea-mail-mediator.sb)
#     mediator_sandbox_current <profile file> <owner home> <ea-bot home>
#                                     # 0 when that file names what this code names
#     pdf_read_wrapper <python> <live tree> <pdf profile>
#                                     # the PDF reader's door out of it (ea-pdf-read)
#
# The Linux unit's sandbox (deploy/mediator-sandbox.sh) in macOS's terms,
# narrowed further. The mediator runs as the owner and holds the mail
# tokens, so a fault in it, or in a tool it runs, reaches whatever the owner
# may reach. The profile lets it write only to:
#   * the resident's home: the request queue, the token files, and every
#     root a mediated file may be delivered to;
#   * /private/tmp (/tmp), an allowed root the resident shares with it;
#   * the owner-private directory and the mediator's staging root, but not
#     what an owner process outside the sandbox loads from there as code,
#     environment, settings or gate state (PRIVATE_READONLY): the services'
#     env files, the chat, mail account and update settings, the plugin
#     lock and its policy, the card and confirmation stores, the record of
#     the owner's words, the web chat's store and keys. The directory
#     itself stays the owner's: only what is in it is written;
#   * the owner's own temporary and cache folders (`getconf
#     DARWIN_USER_TEMP_DIR` and `DARWIN_USER_CACHE_DIR`);
#   * /dev (the terminal, /dev/null), which Linux leaves writable too.
# It reads as before, except the owner's credential stores (HIDDEN): the
# keychains, ~/.ssh, ~/.gnupg, browser profiles, cloud and developer tool
# logins, the owner's own Claude login. Nor may it create a launchd job,
# write a preference, send an Apple Event, reach the keychain's services
# or start launchctl, osascript, open, defaults or security. It mounts and
# unmounts nothing, and does not reach the system's services that do: a
# rule on a path does not hold for what such a service does. Its network
# stays open, as the Linux unit's: a profile names a remote address only as
# localhost or any, so the hosts it calls cannot be listed.
#
# The owner's session, as on Linux (deploy/mediator-sandbox.sh, #941):
#   * no connect to a unix socket except the system's own in /private/var/run
#     (the name lookup, the log) and those under the resident's home, the
#     owner-private directory and the staging root. The owner's key agents
#     (the one launchd keeps in /private/tmp, gpg-agent in ~/.gnupg, where
#     hiding the folder did not stop a connect), terminal multiplexers and
#     editors' servers take commands or give secrets to whoever connects as
#     the owner, and they sit in /private/tmp, the home and the owner's
#     temporary folder;
#   * no look at another process's program path, working directory or
#     open files. The list of processes and a process's memory use stay
#     readable: the PDF reader's memory watch reads them
#     (preprocessor/pdf_child.py).
#
# A sandboxed process may not start a setuid program, so sudo, which the
# resident-side file copies run through (`sudo -u ea-bot`), is the one
# program it starts outside the sandbox (`with no-sandbox`); a profile
# cannot narrow which sudo command that is. sudo runs only what the owner's
# sudoers rules allow without a password: commands as ea-bot, with ea-bot's
# own rights, outside this sandbox; the restart of the two services; and,
# as the owner, the PDF reader's wrapper below. A sandboxed process also may
# not apply a sandbox of its own, so the PDF reader's child, which applies
# its own stricter one (no write, no network, reads only the system and
# Python folders), is started from in here through that wrapper. A later
# rule wins over an earlier one, so each denial follows the grant it
# narrows.

# Under the owner-private directory: what owner processes outside the
# sandbox trust, one a line. "name/" is a folder, "name*" every name it
# begins; the Linux unit's list (deploy/mediator-sandbox.sh) is the same,
# and so is its rule about what is left out: the plugin card tokens and the
# owner plugins' folder, which the mediator writes (consume-token, a plugin
# verb's state directory). A list that grew reaches a Mac with the owner's
# next root step (deploy/macos/install-services.sh); until then the doctor
# says the profile in place is from an older list.
PRIVATE_READONLY="bot.env
secrets.env
chat.json
routing.json
calendars.json
profile.json
policy.json
autonomy-tiers.json
owner-rules.json
privacy-rules.json
privacy-rules-last.json
remote-llm.json
apply-host-confirmed.json
button-payloads.json
draft-confirmations.json
pending-confirmations.json
tool-gateway.token
gate-passkey-origins.json
plugins.lock.json
plugins-policy.json
plugins-staging/
plugin-backups/
plugin-integrity-alerts.json
webchat*
release-signing/
update/
identity.json
closure-policy.json
owner-decisions.jsonl
update.json
accounts.json
native-accounts.json
brand.json
claude.json
claude-cli-cache.json
evals.json
install-check-targets.json
ledger-sync.json
mcp.json
outbound-hosts.json
owner-rooms.json
pack-choice.json
push.json
models-set-up.json
role-vocabulary.json
signature.txt
sites.json
slack_webhooks.json
state-tidy.json
transcripts.json
antigravity-net.json
codex-checked
crontab-template.txt
gate-passkey-pending.json
owner-staged.jsonl
owner-typed-words.jsonl
scheduled-send-rows.json
bot-inflight.json
owner-runs.json
checked-runs/
chat-cards.json
letter-cards.json
case-cards.json
close-proposal-batches.json
reply-queue-cards.json
guestless-events.json
event-claims/
google-signin/
outlook-signin/
hosted-signin/
deploy-pending.json
persistence-digest.json
outbound-review-seen.json
failed-turns.json
commute/
case-links.json
transcript-watch.json
transcript-posts.json
project-renames.json
reply-turns.json
item-threads.json
home-notes.json
resident-pending.json
resident-router.json
instruction-looks.json
preferences-digest-seen.json"
# Under the owner's home: credential stores, neither read nor written.
HIDDEN=".ssh/
.gnupg/
.aws/
.azure/
.config/gcloud/
.config/gh/
.config/op/
.docker/
.kube/
.netrc
.git-credentials
.npmrc
.pypirc
.claude/
.claude.json
Library/Keychains/
Library/Cookies/
Library/Safari/
Library/Mail/
Library/Messages/
Library/Containers/
Library/Group Containers/
Library/Application Support/Google/
Library/Application Support/Firefox/
Library/Application Support/Microsoft Edge/
Library/Application Support/BraveSoftware/
Library/Application Support/Arc/
Library/Application Support/com.apple.TCC/"

_sbpl_quote() { printf '"%s"' "$(printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g')"; }

# _sbpl_paths <base> <list, one a line>: one filter a line for each entry.
_sbpl_paths() {
    local base="$1" w
    printf '%s\n' "$2" | while IFS= read -r w; do
        [ -n "$w" ] || continue
        case "$w" in
            */) printf '    (subpath %s)\n' "$(_sbpl_quote "$base/${w%/}")" ;;
            *\*) printf '    (prefix %s)\n' "$(_sbpl_quote "$base/${w%\*}")" ;;
            *) printf '    (literal %s)\n' "$(_sbpl_quote "$base/$w")" ;;
        esac
    done
}

mediator_sandbox_profile() {
    local owner="$1" bot="$2" tmp="${3:-}" cache="${4:-}" p roots="" socks=""
    for p in /private/var/run "$bot" "$owner/.ea-private" "$owner/.ea-mediator-staging"; do
        socks="$socks
    (remote unix-socket (subpath $(_sbpl_quote "$p")))"
    done
    for p in "$bot" /private/tmp "$owner/.ea-private" "$owner/.ea-mediator-staging" ${tmp:+"$tmp"} ${cache:+"$cache"}; do
        roots="$roots
    (subpath $(_sbpl_quote "$p"))"
    done
    cat <<EOF
(version 1)
; The mail mediator's sandbox, written by deploy/macos/install-services.sh
; from deploy/macos/mediator-sandbox.sh. Do not edit; re-run it.
(allow default)
(deny file-write* (subpath "/"))
(allow file-write*$roots
    (subpath "/dev"))
(deny file-write*
$(_sbpl_paths "$owner/.ea-private" "$PRIVATE_READONLY"))
(deny file-write* (literal $(_sbpl_quote "$owner/.ea-private")))
(deny file-read* file-write*
$(_sbpl_paths "$owner" "$HIDDEN"))
(deny network-outbound (remote unix-socket))
(allow network-outbound$socks)
(deny process-info*)
(allow process-info* (target self))
(allow process-info-listpids)
(allow process-info-rusage)
(deny job-creation)
(deny file-mount file-mount-update file-unmount)
(deny user-preference-write)
(deny appleevent-send)
(deny mach-lookup
    (global-name "com.apple.cfprefsd.daemon") (global-name "com.apple.cfprefsd.agent")
    (global-name "com.apple.SecurityServer") (global-name "com.apple.securityd.xpc")
    (global-name "com.apple.security.agent") (global-name "com.apple.security.authhost")
    (global-name "com.apple.coreservices.appleevents")
    (global-name-prefix "com.apple.DiskArbitration.") (global-name-prefix "com.apple.diskimages")
    (global-name-prefix "com.apple.storagekitd") (global-name-prefix "com.apple.filesystems.fskitd")
    (global-name-prefix "com.apple.fskit.") (global-name-prefix "com.apple.netauth."))
(deny process-exec
    (literal "/bin/launchctl") (literal "/usr/bin/osascript") (literal "/usr/bin/osacompile")
    (literal "/usr/bin/automator") (literal "/usr/bin/open") (literal "/usr/bin/defaults")
    (literal "/usr/bin/security"))
(allow process-exec (literal "/usr/bin/sudo") (with no-sandbox))
EOF
}

# An installed profile stays as the root step wrote it, whatever the code
# lists since. This compares it with the profile the code writes now, from
# the read-only names to the end: the part before holds the owner's
# temporary and cache folders, which only the root step asks macOS for.
mediator_sandbox_current() {
    local have want mark="(deny file-write*
"
    have="$(cat "$1" 2>/dev/null)" && [ -n "$have" ] || return 1
    want="$(mediator_sandbox_profile "$2" "$3")" || return 1
    want="$mark${want#*"$mark"}"
    case "$have" in *"$want") return 0 ;; esac
    return 1
}

# The wrapper takes a page count (or --confined, the level probe) and
# nothing else: whatever calls it, through sudo as the owner, gets the PDF
# reader's child under the PDF reader's own profile, with an empty
# environment. bash -p reads no startup file and no function or option
# from the environment.
pdf_read_wrapper() {
    local py="$1" live="$2" profile="$3"
    cat <<EOF
#!/bin/bash -p
# ea-pdf-read: the PDF reader's child for an owner process inside the mail
# mediator's sandbox. Written by deploy/macos/install-services.sh; do not
# edit. preprocessor/pdf_child.py starts it as
#     sudo -n -u <owner> $(dirname "$profile")/ea-pdf-read <max pages>|--confined
# (the sudoers rule names this file alone), with the PDF on stdin.
case "\${1:-}" in
    --confined) flag=--confined; pages="" ;;
    [1-9]|[1-9][0-9]|[1-9][0-9][0-9]) flag=--child; pages="\$1" ;;
    *) echo "usage: ea-pdf-read <max pages>|--confined" >&2; exit 2 ;;
esac
cd / || exit 1
exec /usr/bin/env -i PATH=/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin LANG=C.UTF-8 LC_ALL=C.UTF-8 \\
    /usr/bin/sandbox-exec -f $(printf "%q" "$profile") $(printf "%q" "$py") -I -B $(printf "%q" "$live/preprocessor/pdf_child.py") \$flag \$pages
EOF
}
