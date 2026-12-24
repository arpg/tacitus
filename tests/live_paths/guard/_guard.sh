#!/bin/sh
# The guard for a host tool no test may run for real: the owner's
# crontab, the service managers, pip, root through sudo, containers. A
# test puts a stub of its own before the guard on PATH, or
# runs nothing; a stub that is missing (its directory gone mid-run) lands
# here, never on the host's tool.
#
# Called as: _guard.sh <tool> <its arguments>. A change to the host (a
# crontab written, a unit started, a package installed, root through
# sudo) is refused, exit 126, and logged where the wall reads the file's
# live-path records (WALL_LIVE_LOG), so the file fails and is named
# (tests/run_wall.py). With WALL_GUARD_READS=1 (the wall's own guard) a
# read is answered as a host with none of it installed would answer, the
# way a clean CI runner does: no crontab, no such unit, no time service.
# One form passes to the host: the resident child, `sudo -u <resident>`
# (with -n and -l allowed), which the boundary tests run for real.
name=${1##*/}
shift
reads=${WALL_GUARD_READS:-0}
case "$name" in
    sudo)
        resident=${EA_RESIDENT_USER:-ea-bot}
        user=; want=
        for a in "$@"; do
            if [ "$want" = 1 ]; then user=$a; want=; continue; fi
            case "$a" in
                -u) want=1 ;;
                -n|-l) ;;
                *) break ;;
            esac
        done
        if [ "$user" = "$resident" ]; then
            for real in /usr/bin/sudo /bin/sudo /usr/local/bin/sudo /opt/homebrew/bin/sudo; do
                [ -x "$real" ] && exec "$real" "$@"
            done
        fi ;;
    crontab)
        if [ "$reads" = 1 ] && [ "$1" = -l ] && [ $# -eq 1 ]; then
            echo "no crontab for $(id -un 2>/dev/null || echo you)" >&2
            exit 1
        fi ;;
    systemctl)
        if [ "$reads" = 1 ]; then
            verb=
            for a in "$@"; do case "$a" in -*) ;; *) verb=$a; break ;; esac; done
            case "$verb" in
                is-active|is-failed) echo inactive; exit 3 ;;
                is-enabled) echo disabled; exit 1 ;;
                cat) echo "No files found for the unit." >&2; exit 1 ;;
                status) echo "Unit could not be found." >&2; exit 4 ;;
                show)
                    prev=
                    for a in "$@"; do
                        if [ "$prev" = -p ]; then
                            case "$a" in
                                LoadState) echo not-found ;;
                                ActiveState) echo inactive ;;
                                SubState) echo dead ;;
                                MainPID) echo 0 ;;
                                *) echo ;;
                            esac
                        fi
                        prev=$a
                    done
                    exit 0 ;;
                list-units|list-unit-files|list-timers) exit 0 ;;
            esac
        fi ;;
    launchctl)
        if [ "$reads" = 1 ] && { [ "$1" = print ] || [ "$1" = list ]; }; then
            echo "Could not find service." >&2
            exit 113
        fi ;;
    loginctl)
        if [ "$reads" = 1 ] && [ "$1" = show-user ]; then
            echo "Linger=no"
            exit 0
        fi ;;
    tailscale)
        if [ "$reads" = 1 ]; then
            verb=
            for a in "$@"; do case "$a" in -*) ;; *) verb=$a; break ;; esac; done
            case "$verb" in
                status|ip|whois|ping|netcheck|version|metrics|dns|id-token)
                    echo "failed to connect to local tailscaled; it doesn't appear to be running" >&2
                    exit 1 ;;
                serve|funnel)
                    for a in "$@"; do
                        if [ "$a" = status ]; then
                            echo "failed to connect to local tailscaled; it doesn't appear to be running" >&2
                            exit 1
                        fi
                    done ;;
            esac
        fi ;;
    timedatectl)
        if [ "$reads" = 1 ] && { [ "$1" = show ] || [ "$1" = status ]; }; then
            echo "Failed to connect to bus: no time service here" >&2
            exit 1
        fi ;;
esac
said=$(printf '%s' "$*" | cut -c1-80 | tr -d '"\\')
if [ -n "${WALL_LIVE_LOG:-}" ]; then
    mkdir -p "$WALL_LIVE_LOG" 2>/dev/null &&
        printf '{"event": "tool", "path": "%s %s", "argv": ["%s"], "stack": []}\n' \
            "$name" "$said" "$name" >> "$WALL_LIVE_LOG/tool-$$.jsonl"
fi
echo "tests: the host's $name is not for tests ($name $said); a test runs a stub before the guard on PATH" >&2
exit 126
