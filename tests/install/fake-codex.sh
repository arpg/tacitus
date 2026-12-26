#!/bin/sh
# A made-up Codex, for the install check of a person who uses Codex alone
# (scripts/dev/vm_install_check.py --models codex). It has no account, no
# model and no network. It answers what setup asks of the real program:
#
#   codex --version
#   codex login status         signed in when its settings folder holds the
#                              made-up sign-in file
#   codex login --device-auth  writes that file
#   codex exec ... -o FILE -   the word OK, as the last message and as events
#   codex sandbox ... -- CMD   on a Mac only: CMD under the system's own
#                              sandbox, with writes in this folder and no
#                              network
set -eu
home="${CODEX_HOME:-$HOME/.codex}"
for a in "$@"; do
    case "$a" in
        --) break ;;
        --version) echo "codex-cli 0.0.0-made-up"; exit 0 ;;
        --help) echo "a made-up Codex, for the install check"; exit 0 ;;
    esac
done
case "${1:-} ${2:-}" in
    "login status")
        if [ -s "$home/auth.json" ]; then
            echo "Logged in using a made-up account" >&2
            exit 0
        fi
        echo "Not logged in" >&2
        exit 1 ;;
    "login --device-auth")
        (umask 077 && mkdir -p "$home" && printf '{"made_up": true}\n' > "$home/auth.json")
        echo "Successfully logged in" >&2 ;;
    "exec "*)
        [ -s "$home/auth.json" ] || { echo "Not logged in" >&2; exit 1; }
        last=""
        before=""
        for a in "$@"; do
            [ "$before" != -o ] || last="$a"
            before="$a"
        done
        cat >/dev/null
        [ -z "$last" ] || printf 'OK\n' > "$last"
        echo '{"type":"thread.started","thread_id":"made-up"}'
        echo '{"type":"item.completed","item":{"id":"item_0","type":"agent_message","text":"OK"}}'
        echo '{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}' ;;
    "sandbox "*)
        while [ "$1" != -- ]; do shift; done
        shift
        [ -x /usr/bin/sandbox-exec ] || { echo "the made-up Codex has a sandbox on a Mac only" >&2; exit 1; }
        CODEX_SANDBOX_NETWORK_DISABLED=1
        export CODEX_SANDBOX_NETWORK_DISABLED
        exec /usr/bin/sandbox-exec -D "ROOT=$(pwd -P)" -p '(version 1)
(allow default)
(deny network*)
(deny file-write*)
(allow file-write* (subpath (param "ROOT")) (literal "/dev/null"))' "$@" ;;
    *) echo "the made-up Codex does not know: $*" >&2; exit 2 ;;
esac
