# harden-steps.sh: two parts of deploy/harden-permissions.sh that the tests
# run on their own. Sourced, never run.
#
#   live_code_source REPO LIVE OWNER
#       Where the code for LIVE comes from on an install with no update
#       channel. Prints "git" when REPO is a git checkout the owner can
#       read (its HEAD is copied to LIVE), or "self" when REPO is LIVE
#       itself, a plain folder with no git data: the script was started
#       from the deployed copy, there is nothing newer to copy, and the
#       code stays as it is. Returns 1 for any other folder with no git
#       data: its code cannot be told from a half-copied tree.
#
#   dropin_keep FILE            before a unit drop-in is rewritten
#   dropin_kept FILE UNIT       after it
#   dropin_undo_print           at the end of the run
#       A drop-in this run changes stays beside the new one as
#       FILE.before-<date>-<time>, a name systemd does not read (it reads
#       only names that end in .conf). DROPIN_WAS is that copy's path ("" when the
#       drop-in is new or did not change), and dropin_undo_print prints
#       the commands that put each changed one back.

live_code_source(){
    local repo="$1" live="$2" owner="$3"
    if runuser -u "$owner" -- git -C "$repo" rev-parse --verify -q HEAD >/dev/null 2>&1; then
        echo git
        return 0
    fi
    if [ -d "$live" ] && [ ! -L "$live" ] && [ "$(cd "$repo" && pwd -P)" = "$(cd "$live" && pwd -P)" ]; then
        echo self
        return 0
    fi
    return 1
}

# What to say when the code cannot be copied: REPO has no git data.
no_git_message(){
    echo "$1 has no git data, so its code cannot be copied to $2."
    echo "Run this from your checkout, the folder you cloned with git:  sudo bash <your checkout>/deploy/apply-host.sh"
    echo "$2 is unchanged."
}

DROPIN_UNDO=""
DROPIN_WAS=""

dropin_keep(){
    rm -f "$1.this-run"
    [ ! -f "$1" ] || cp -p "$1" "$1.this-run"
}

dropin_kept(){
    local file="$1" unit="$2"
    DROPIN_WAS=""
    [ -f "$file.this-run" ] || return 0
    if cmp -s "$file.this-run" "$file"; then
        rm -f "$file.this-run"
        return 0
    fi
    DROPIN_WAS="$file.before-$(date +%Y%m%d-%H%M%S)"
    mv -f "$file.this-run" "$DROPIN_WAS"
    DROPIN_UNDO="${DROPIN_UNDO}sudo cp -p $DROPIN_WAS $file && sudo systemctl daemon-reload && sudo systemctl restart $unit
"
    echo "  $unit: its drop-in changed; the one it replaces is kept as $DROPIN_WAS"
}

dropin_undo_print(){
    [ -n "$DROPIN_UNDO" ] || return 0
    echo "[harden] to put a drop-in back as it was before this run:"
    printf '%s' "$DROPIN_UNDO" | sed 's/^/[harden]   /'
}
