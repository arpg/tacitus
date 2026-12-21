# mediator-sandbox.sh: the mail mediator's sandbox on macOS.
# Sourced, not run: deploy/macos/install-services.sh writes what these
# functions print, root-owned, next to the launcher, and the mediator's
# LaunchDaemon starts it through the launcher with --sandbox, so
# /usr/bin/sandbox-exec confines the mediator and every tool it runs.
#
#     mediator_sandbox_profile <owner home> <ea-bot home> [<temp dir> <cache dir>]
#                                     # the mediator's profile (ea-mail-mediator.sb)
#     pdf_read_wrapper <python> <live tree> <pdf profile>
#                                     # the PDF reader's door out of it (ea-pdf-read)
#
# The Linux unit's sandbox (deploy/mediator-sandbox.sh) in macOS's terms.
# The mediator runs as the owner and holds the mail tokens, so a fault in
# it, or in a tool it runs, reaches whatever the owner may write. The
# profile lets it read as before and write only to:
#   * the resident's home: the request queue, the token files, and every
#     root a mediated file may be delivered to;
#   * /private/tmp (/tmp), an allowed root the resident shares with it;
#   * the owner-private directory and the mediator's staging root;
#   * the owner's own temporary and cache folders (`getconf
#     DARWIN_USER_TEMP_DIR` and `DARWIN_USER_CACHE_DIR`), which macOS gives
#     each user beside /tmp;
#   * /dev (the terminal, /dev/null), which Linux leaves writable too.
# The owner's ~/.ssh and ~/.gnupg can be neither read nor written.
#
# A sandboxed process may not start a setuid program, so sudo, which the
# resident-side file copies run through (`sudo -u ea-bot`), is the one
# program it starts outside the sandbox (`with no-sandbox`). sudo then
# runs only what the owner's sudoers rules allow without a password:
# commands as ea-bot, which write only where ea-bot may; the restart of
# the two services; and, as the owner, the PDF reader's wrapper below. A
# sandboxed process also may not apply a sandbox of its own, so the PDF
# reader's child, which applies its own stricter one (no write, no
# network, reads only the system and Python folders), is started from in
# here through that wrapper. A later rule wins over an earlier one, so the
# grants follow the denial of every write and the hidden folders come last.

_sbpl_quote() { printf '"%s"' "$(printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g')"; }

mediator_sandbox_profile() {
    local owner="$1" bot="$2" tmp="${3:-}" cache="${4:-}" p roots=""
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
(deny file-read* file-write*
    (subpath $(_sbpl_quote "$owner/.ssh"))
    (subpath $(_sbpl_quote "$owner/.gnupg")))
(allow process-exec (literal "/usr/bin/sudo") (with no-sandbox))
EOF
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
