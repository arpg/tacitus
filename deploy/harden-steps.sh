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
#   live_tree_problem LIVE OWNER
#       The first path under LIVE that is not the owner's alone: one that
#       neither OWNER nor root owns, or that group or others can write
#       (links aside). Prints nothing for a tree only the owner can change.
#       The "self" case copies no code over LIVE, so it asks this before
#       the services are pointed at it.
#
#   dropin_keep FILE              before a unit drop-in is rewritten
#   dropin_kept FILE UNIT [NOTE]  after it
#   dropin_undo_print             when the run ends, however it ends
#       A drop-in this run changes stays beside the new one as
#       FILE.before-<date>-<time>, a name systemd does not read (it reads
#       only names that end in .conf). DROPIN_WAS is that copy's path ("" when the
#       drop-in is new or did not change), and dropin_undo_print prints
#       the commands that put each changed one back, once (NOTE, when
#       given, under that unit's command). The newest DROPIN_KEEP copies
#       of a drop-in stay; older ones are removed. A copy a run left
#       half-way (FILE.this-run) is kept as FILE.before-<date>-<time>-unfinished.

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

live_tree_problem(){
    find "$1" \( \( ! -user "$2" ! -user root \) -o -perm /022 \) ! -type l -print -quit 2>/dev/null || true
}

# What to say when the code cannot be copied: REPO has no git data.
no_git_message(){
    echo "$1 has no git data, so its code cannot be copied to $2."
    echo "Run this from your checkout, the folder you cloned with git:  sudo bash <your checkout>/deploy/apply-host.sh"
    echo "$2 is unchanged."
}

DROPIN_UNDO=""
DROPIN_WAS=""
DROPIN_KEEP=3

# Remove all but the newest DROPIN_KEEP kept copies of FILE (their names
# sort by date).
dropin_prune(){
    local old
    { ls -1 "$1".before-* 2>/dev/null || true; } | sort -r | tail -n +"$((DROPIN_KEEP + 1))" | while IFS= read -r old; do
        rm -f "$old"
    done
}

dropin_keep(){
    local left
    if [ -f "$1.this-run" ]; then
        # An earlier run stopped between its copy and its write: that copy
        # may be the only one of the drop-in from before it.
        left="$1.before-$(date +%Y%m%d-%H%M%S)-unfinished"
        mv -f "$1.this-run" "$left"
        echo "  an earlier run stopped part-way: the drop-in it was replacing is kept as $left"
    fi
    [ ! -f "$1" ] || cp -p "$1" "$1.this-run"
}

dropin_kept(){
    local file="$1" unit="$2" note="${3:-}"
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
    [ -z "$note" ] || DROPIN_UNDO="${DROPIN_UNDO}  ($note)
"
    echo "  $unit: its drop-in changed; the one it replaces is kept as $DROPIN_WAS"
    dropin_prune "$file"
}

# Prints the way back once: the run's last lines call it, and so does the
# script's EXIT trap, for a run that stops before them.
dropin_undo_print(){
    [ -n "$DROPIN_UNDO" ] || return 0
    echo "[harden] to put a drop-in back as it was before this run:"
    printf '%s' "$DROPIN_UNDO" | sed 's/^/[harden]   /'
    DROPIN_UNDO=""
}
