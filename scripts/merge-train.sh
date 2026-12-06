#!/usr/bin/env bash
#
# The merge train: lands pull requests on main in the order given, each by
# a squash merge once its required check is green.
#
#   scripts/merge-train.sh 101 102 103          the plan; nothing changes
#   scripts/merge-train.sh --go 101 102 103     merge them, in this order
#
# The plan fetches each head and simulates each squash merge against the
# main that would exist after the ones before it: one synthetic commit per
# merge (git commit-tree on the tree `git merge-tree --write-tree` gives),
# so a conflict that appears only once an earlier pull request lands shows
# before anything merges. For each one it prints: merges clean, will
# conflict in <files>, or is not green yet.
#
# --go takes them in order. For each: it stops on a conflict with main, with
# the files and the commands to resolve it (it never resolves one); waits
# for the required check on the head, a line per state, up to --timeout;
# stops on a red check with the failed jobs and the command to read them;
# squash merges with `gh pr merge --squash --match-head-commit <head>`, so a
# head pushed during the wait is never merged unchecked; and confirms the
# merge before it goes on. It never arms auto-merge (GitHub would merge in
# the order the checks finish), never pushes and never force pushes. A
# merged pull request is skipped, so after a stop the same command goes on
# from there. At the end it prints one summary and the command that
# deploys (git pull in the checkout that deploys), which it never runs.
#
# It writes no working tree and moves no branch, not even a remote-tracking
# one: git objects, and refs under refs/merge-train/ only, so it runs from
# any worktree.
#
# Options:
#   --go               merge (without it, the plan)
#   --plan             the plan (the default)
#   --remote NAME      the remote that holds the base and refs/pull/* (origin)
#   --base BRANCH      the branch the pull requests merge into (main)
#   --check NAME       the required check (ci)
#   --timeout T        the wait for one pull request's check: 90s, 45m, 2h (60m)
#   --poll SECONDS     between two reads of the check (30)
#   --repo OWNER/NAME  the repository gh acts on (default: the one gh finds)
#
# Exit: 0 every pull request merged, or the plan printed; 1 a usage or
# setup error; 2 the train stopped (the summary says why).

set -uo pipefail

MODE=plan
REMOTE=origin
BASE=main
CHECK=ci
TIMEOUT=3600
POLL=30
GH_REPO=""
# Seconds to wait for GitHub to settle whether a pull request is
# mergeable, and to record a merge.
SETTLE=${MERGE_TRAIN_SETTLE:-60}
NS=refs/merge-train
SEP=$'\x1f'
PRS=()

usage() {
    cat >&2 <<'EOF'
usage: scripts/merge-train.sh [--go] [--remote NAME] [--base BRANCH] [--check NAME]
                              [--timeout 60m] [--poll 30] [--repo OWNER/NAME] PR [PR ...]
  without --go it prints the plan and changes nothing
EOF
    exit 1
}

die() { echo "merge-train: $*" >&2; exit 1; }
say() { printf '%s %s\n' "$(date +%H:%M:%S)" "$*"; }

seconds_of() {
    [[ $1 =~ ^([0-9]+)([smh]?)$ ]] || die "--timeout takes 90s, 45m or 2h, not '$1'"
    case ${BASH_REMATCH[2]} in
        s) echo "${BASH_REMATCH[1]}" ;;
        h) echo $(( BASH_REMATCH[1] * 3600 )) ;;
        *) echo $(( BASH_REMATCH[1] * 60 )) ;;
    esac
}

minutes() { local s=$1; (( s < 120 )) && echo "${s}s" || echo "$(( s / 60 ))m"; }

while [[ $# -gt 0 ]]; do
    case $1 in
        --go) MODE=go; shift ;;
        --plan) MODE=plan; shift ;;
        --remote) [[ $# -ge 2 ]] || usage; REMOTE=$2; shift 2 ;;
        --base) [[ $# -ge 2 ]] || usage; BASE=$2; shift 2 ;;
        --check) [[ $# -ge 2 ]] || usage; CHECK=$2; shift 2 ;;
        --timeout) [[ $# -ge 2 ]] || usage; TIMEOUT=$(seconds_of "$2") || exit 1; shift 2 ;;
        --poll) [[ $# -ge 2 && $2 =~ ^[0-9]+(\.[0-9]+)?$ ]] || die "--poll takes seconds"; POLL=$2; shift 2 ;;
        --repo) [[ $# -ge 2 ]] || usage; GH_REPO=$2; shift 2 ;;
        -h|--help) usage ;;
        -*) echo "merge-train: unknown option $1" >&2; usage ;;
        *)
            n=${1#\#}
            [[ $n =~ ^[1-9][0-9]*$ ]] || die "'$1' is not a pull request number"
            for seen in "${PRS[@]+"${PRS[@]}"}"; do
                [[ $seen == "$n" ]] && die "#$n is listed twice"
            done
            PRS+=("$n"); shift ;;
    esac
done
[[ ${#PRS[@]} -gt 0 ]] || usage

command -v gh >/dev/null 2>&1 || die "gh is not on PATH (https://cli.github.com)"
command -v python3 >/dev/null 2>&1 || die "python3 is not on PATH"
git rev-parse --git-dir >/dev/null 2>&1 || die "run it inside a checkout of the repository"
MT_HELP=$(git merge-tree -h 2>&1 || true)
[[ $MT_HELP == *--write-tree* ]] \
    || die "git $(git --version | awk '{print $3}') has no 'merge-tree --write-tree'; it needs git 2.38 or newer"
git remote get-url "$REMOTE" >/dev/null 2>&1 || die "no remote named '$REMOTE' (--remote)"

ghr() {
    if [[ -n $GH_REPO ]]; then gh "$@" --repo "$GH_REPO"; else gh "$@"; fi
}

# The fields of `gh pr view --json`, one line separated by \x1f: state,
# draft, base, head oid, head branch, merge commit, mergeable, title, then
# the required check's state (pass, fail, pending, none), the other checks
# that failed, and the Actions run of a failed or required check.
read -r -d '' PY <<'EOF'
import json, re, sys
d = json.load(sys.stdin)
check = sys.argv[1]

def state(c):
    if "status" not in c and ("state" in c or c.get("__typename") == "StatusContext"):
        return {"SUCCESS": "pass", "FAILURE": "fail", "ERROR": "fail"}.get((c.get("state") or "").upper(), "pending")
    if (c.get("status") or "").upper() != "COMPLETED":
        return "pending"
    con = (c.get("conclusion") or "").upper()
    if con in ("SUCCESS", "NEUTRAL", "SKIPPED"):
        return "pass"
    return "pending" if con in ("", "STALE") else "fail"

def name(c):
    return c.get("name") or c.get("context") or "?"

roll = [c for c in d.get("statusCheckRollup") or [] if isinstance(c, dict)]
req = [state(c) for c in roll if name(c) == check]
ck = "none" if not req else "fail" if "fail" in req else "pending" if "pending" in req else "pass"
failed = list(dict.fromkeys(name(c) for c in roll if state(c) == "fail" and name(c) != check))
run = ""
for c in [c for c in roll if state(c) == "fail"] + [c for c in roll if name(c) == check]:
    m = re.search(r"/actions/runs/(\d+)", c.get("detailsUrl") or c.get("targetUrl") or "")
    if m:
        run = m.group(1)
        break
one = lambda s: " ".join(str(s or "").split())
print("\x1f".join([one(d.get("state")), "true" if d.get("isDraft") else "false", one(d.get("baseRefName")),
                   one(d.get("headRefOid")), one(d.get("headRefName")), one((d.get("mergeCommit") or {}).get("oid")),
                   one(d.get("mergeable")), one(d.get("title")), ck, ", ".join(failed), run]))
EOF

# read_pr N: sets PR_* and CK_*; returns 1 with ERR when gh cannot read it.
read_pr() {
    local json line
    if ! json=$(ghr pr view "$1" --json state,isDraft,baseRefName,headRefOid,headRefName,mergeCommit,mergeable,title,statusCheckRollup 2>&1); then
        ERR=$(printf '%s' "$json" | head -3 | tr '\n' ' ')
        return 1
    fi
    if ! line=$(printf '%s' "$json" | python3 -c "$PY" "$CHECK" 2>&1); then
        ERR="gh gave no pull request: $(printf '%s' "$json" | head -c 200)"
        return 1
    fi
    IFS=$SEP read -r PR_STATE PR_DRAFT PR_BASE PR_HEAD PR_BRANCH PR_MERGED PR_MERGEABLE PR_TITLE \
        CK_STATE CK_FAILED CK_RUN <<<"$line"
    return 0
}

fetch_base() {
    git fetch -q --no-tags --no-write-fetch-head --refmap= "$REMOTE" "+refs/heads/$BASE:$NS/$BASE" 2>&1
}

fetch_pr() {
    git fetch -q --no-tags --no-write-fetch-head --refmap= "$REMOTE" "+refs/pull/$1/head:$NS/pr/$1" 2>&1
}

# simulate BASE_COMMIT HEAD: the squash merge of HEAD onto BASE_COMMIT.
# Sets SIM_TREE and SIM_FILES (the conflicted files, comma separated);
# returns 0 clean, 1 conflicts, 2 when git cannot merge them at all.
simulate() {
    local out rc
    out=$(git merge-tree --write-tree --name-only --no-messages "$1" "$2" 2>&1)
    rc=$?
    SIM_TREE=$(printf '%s\n' "$out" | head -1)
    SIM_FILES=$(printf '%s\n' "$out" | tail -n +2 | awk 'NF && !seen[$0]++ {printf "%s%s", (n++ ? ", " : ""), $0}')
    if (( rc > 1 )); then
        SIM_FILES=$(printf '%s' "$out" | head -2 | tr '\n' ' ')
        return 2
    fi
    return "$rc"
}

# squash TREE PARENT N: a synthetic squash commit, never on a ref.
squash() {
    GIT_AUTHOR_NAME=merge-train GIT_AUTHOR_EMAIL=merge-train@localhost \
    GIT_COMMITTER_NAME=merge-train GIT_COMMITTER_EMAIL=merge-train@localhost \
        git commit-tree "$1" -p "$2" -m "merge-train plan: #$3"
}

short() { printf '%s' "${1:0:7}"; }

check_words() {
    case $CK_STATE in
        pass) echo "$CHECK green" ;;
        fail) echo "$CHECK failed${CK_FAILED:+ (failed jobs: $CK_FAILED)}" ;;
        pending) echo "not green yet ($CHECK running)" ;;
        *) echo "not green yet (no $CHECK check yet)" ;;
    esac
}

# ── the plan ─────────────────────────────────────────────────────────

plan() {
    local err n sim after="" stop_at="" stop_why="" would=0 waits=() rc line
    err=$(fetch_base) || die "could not fetch $BASE from $REMOTE: $err"
    sim=$(git rev-parse "$NS/$BASE")
    echo "Plan for ${PRS[*]/#/#} into $BASE at $(short "$sim"); nothing is changed."
    for n in "${PRS[@]}"; do
        if ! read_pr "$n"; then
            echo "  #$n could not be read: $ERR"
            [[ -n $stop_at ]] || { stop_at=$n; stop_why="gh could not read it"; }
            continue
        fi
        case $PR_STATE in
            MERGED) echo "  #$n merged already, in $(short "$PR_MERGED"): $PR_TITLE"; continue ;;
            CLOSED) echo "  #$n is closed without a merge: $PR_TITLE"
                    [[ -n $stop_at ]] || { stop_at=$n; stop_why="it is closed"; }
                    continue ;;
        esac
        if [[ $PR_BASE != "$BASE" ]]; then
            echo "  #$n targets $PR_BASE, not $BASE: $PR_TITLE"
            [[ -n $stop_at ]] || { stop_at=$n; stop_why="it targets $PR_BASE"; }
            continue
        fi
        if ! err=$(fetch_pr "$n"); then
            echo "  #$n: its head could not be fetched: $err"
            [[ -n $stop_at ]] || { stop_at=$n; stop_why="its head could not be fetched"; }
            continue
        fi
        simulate "$sim" "$NS/pr/$n"
        rc=$?
        if (( rc == 0 )); then
            sim=$(squash "$SIM_TREE" "$sim" "$n")
            line="merges clean${after:+ after$after}"
            after+=" #$n"
        elif (( rc == 1 )); then
            line="will conflict in $SIM_FILES${after:+ (after$after)}"
            [[ -n $stop_at ]] || { stop_at=$n; stop_why="it will conflict in $SIM_FILES"; }
        else
            line="cannot be merged: $SIM_FILES"
            [[ -n $stop_at ]] || { stop_at=$n; stop_why="git cannot merge it"; }
        fi
        line+="; $(check_words)"
        [[ $PR_DRAFT == true ]] && line+="; a draft"
        echo "  #$n $line: $PR_TITLE"
        if [[ -z $stop_at ]]; then
            if [[ $PR_DRAFT == true ]]; then stop_at=$n; stop_why="it is a draft"
            elif [[ $CK_STATE == fail ]]; then stop_at=$n; stop_why="its $CHECK check failed"
            elif (( rc == 0 )); then
                would=$((would + 1))
                [[ $CK_STATE == pass ]] || waits+=("#$n")
            fi
        fi
    done
    if [[ -n $stop_at ]]; then
        echo "--go now would merge $would and stop at #$stop_at: $stop_why."
    elif (( would == 0 )); then
        echo "--go now would merge nothing: every one is merged already."
    else
        echo "--go would merge $would in this order${waits[0]+, waiting for $CHECK on ${waits[*]}}."
    fi
    echo "Run: $0 --go ${PRS[*]}"
    exit 0
}

# ── the train ────────────────────────────────────────────────────────

SUMMARY=()
MERGED_NOW=0
STOP_LINES=()

remaining_from() {
    local n=$1 out="" on=false p
    for p in "${PRS[@]}"; do
        [[ $p == "$n" ]] && on=true
        $on && out+=" $p"
    done
    printf '%s' "${out# }"
}

stop() {
    local n=$1 why=$2
    say "#$n stopped: $why"
    SUMMARY+=("#$n  stopped: $why")
    local p reached=false
    for p in "${PRS[@]}"; do
        if $reached; then SUMMARY+=("#$p  not reached"); fi
        [[ $p == "$n" ]] && reached=true
    done
    finish 2
}

conflict_stop() {
    local n=$1 files=$2
    STOP_LINES+=(
        "To resolve it on its branch:"
        "  gh pr checkout $n${GH_REPO:+ --repo $GH_REPO}"
        "  git fetch $REMOTE $BASE"
        "  git merge $REMOTE/$BASE"
        "  # fix ${files:-the conflicted files}, then"
        "  git add ${files//, / } && git commit"
        "  git push"
        "Then run the train again once its $CHECK check is green:"
        "  $0 --go $(remaining_from "$n")"
    )
    stop "$n" "it conflicts with $BASE in ${files:-files GitHub names}"
}

deploy_line() {
    local dir branch
    if [[ -n ${MERGE_TRAIN_DEPLOY_DIR:-} ]]; then
        echo "To deploy (not run): git -C $MERGE_TRAIN_DEPLOY_DIR pull"
        return
    fi
    dir=$(git worktree list --porcelain | awk '/^worktree /{sub(/^worktree /, ""); print; exit}')
    branch=$(git worktree list --porcelain | awk '/^branch /{print $2; exit} /^$/{exit}')
    if [[ -n $dir && $branch == "refs/heads/$BASE" ]]; then
        echo "To deploy (not run): git -C $dir pull"
    else
        echo "To deploy (not run): git pull, in the checkout on $BASE that deploys"
    fi
}

finish() {
    local code=$1 line
    echo
    echo "Merge train: $MERGED_NOW merged$( (( code == 0 )) && echo ", nothing stopped" || echo ", stopped")."
    for line in "${SUMMARY[@]+"${SUMMARY[@]}"}"; do echo "  $line"; done
    if (( ${#STOP_LINES[@]} )); then
        echo
        for line in "${STOP_LINES[@]}"; do echo "$line"; done
    fi
    if (( MERGED_NOW > 0 )); then
        echo
        deploy_line
    fi
    exit "$code"
}

# wait_for_check N: until the required check on the head is green; stops
# the train on a red check, a conflict or the timeout.
wait_for_check() {
    local n=$1 start=$SECONDS shown="" head=$PR_HEAD beat=$SECONDS now
    while :; do
        case $CK_STATE in
            pass) return 0 ;;
            fail)
                local cmd="gh pr checks $n${GH_REPO:+ --repo $GH_REPO}"
                [[ -n $CK_RUN ]] && cmd="gh run view $CK_RUN --log-failed${GH_REPO:+ --repo $GH_REPO}   (or: $cmd)"
                STOP_LINES+=(
                    "Its $CHECK check failed on $(short "$PR_HEAD")${CK_FAILED:+; failed jobs: $CK_FAILED}."
                    "See them: $cmd"
                    "Once a fix is pushed, the train goes on from there:"
                    "  $0 --go $(remaining_from "$n")"
                )
                stop "$n" "its $CHECK check failed${CK_FAILED:+ (failed jobs: $CK_FAILED)}"
                ;;
        esac
        if (( SECONDS - start >= TIMEOUT )); then
            STOP_LINES+=("Its $CHECK check is still $CK_STATE after $(minutes "$TIMEOUT"); run the train again, with a longer --timeout:"
                         "  $0 --go --timeout $(( TIMEOUT / 60 + 30 ))m $(remaining_from "$n")")
            stop "$n" "its $CHECK check was not green after $(minutes "$TIMEOUT") ($CK_STATE)"
        fi
        now="$CK_STATE $PR_HEAD"
        if [[ $now != "$shown" ]] || (( SECONDS - beat >= 300 )); then
            say "#$n $CHECK ${CK_STATE/none/not started} on $(short "$PR_HEAD"), waited $(minutes $((SECONDS - start))) of $(minutes "$TIMEOUT")"
            shown=$now
            beat=$SECONDS
        fi
        sleep "$POLL"
        read_pr "$n" || stop "$n" "gh could not read it: $ERR"
        case $PR_STATE in
            MERGED) return 0 ;;
            CLOSED) stop "$n" "it was closed while the train waited" ;;
        esac
        if [[ $PR_HEAD != "$head" ]]; then
            say "#$n has a new head $(short "$PR_HEAD"); waiting for its $CHECK check"
            head=$PR_HEAD
            ensure_merges "$n"
        fi
    done
}

# ensure_merges N: fetch the base and the head; stop on a conflict.
ensure_merges() {
    local n=$1 err rc
    err=$(fetch_base) || stop "$n" "could not fetch $BASE: $err"
    err=$(fetch_pr "$n") || stop "$n" "could not fetch its head: $err"
    simulate "$NS/$BASE" "$NS/pr/$n"
    rc=$?
    (( rc == 1 )) && conflict_stop "$n" "$SIM_FILES"
    (( rc > 1 )) && stop "$n" "git cannot merge it: $SIM_FILES"
    return 0
}

go() {
    local n tries err out
    say "Merge train: ${PRS[*]/#/#} into $BASE, in this order; each waits up to $(minutes "$TIMEOUT") for $CHECK."
    for n in "${PRS[@]}"; do
        read_pr "$n" || stop "$n" "gh could not read it: $ERR"
        case $PR_STATE in
            MERGED)
                say "#$n merged already, in $(short "$PR_MERGED"); skipped"
                SUMMARY+=("#$n  merged before, in $(short "$PR_MERGED"): $PR_TITLE")
                continue ;;
            CLOSED) stop "$n" "it is closed without a merge" ;;
        esac
        [[ $PR_DRAFT == true ]] && stop "$n" "it is a draft; mark it ready for review"
        [[ $PR_BASE == "$BASE" ]] || stop "$n" "it targets $PR_BASE, not $BASE"
        ensure_merges "$n"
        wait_for_check "$n"
        if [[ $PR_STATE == MERGED ]]; then
            say "#$n was merged while the train waited, not by it, in $(short "$PR_MERGED")"
            SUMMARY+=("#$n  merged meanwhile, not by the train, in $(short "$PR_MERGED"): $PR_TITLE")
            continue
        else
            ensure_merges "$n"
            tries=0
            while [[ $PR_MERGEABLE == UNKNOWN ]] && (( tries * 3 < SETTLE )); do
                sleep 3
                tries=$((tries + 1))
                read_pr "$n" || stop "$n" "gh could not read it: $ERR"
            done
            if [[ $PR_MERGEABLE == CONFLICTING ]]; then
                conflict_stop "$n" ""
            fi
            [[ $CK_STATE == pass ]] || { wait_for_check "$n"; }
            say "#$n $CHECK green on $(short "$PR_HEAD"); squash merging"
            if ! out=$(ghr pr merge "$n" --squash --match-head-commit "$PR_HEAD" 2>&1); then
                STOP_LINES+=("gh pr merge said: $(printf '%s' "$out" | head -5 | tr '\n' ' ')")
                stop "$n" "gh pr merge did not merge it"
            fi
            tries=0
            read_pr "$n" || stop "$n" "gh could not read it after the merge: $ERR"
            while [[ $PR_STATE != MERGED ]] && (( tries * 2 < SETTLE )); do
                sleep 2
                tries=$((tries + 1))
                read_pr "$n" || stop "$n" "gh could not read it after the merge: $ERR"
            done
            [[ $PR_STATE == MERGED ]] || stop "$n" "the merge was asked for, and GitHub still shows it $PR_STATE"
            MERGED_NOW=$((MERGED_NOW + 1))
        fi
        say "#$n merged in $(short "$PR_MERGED")"
        SUMMARY+=("#$n  merged in $(short "$PR_MERGED"): $PR_TITLE")
    done
    finish 0
}

if [[ $MODE == go ]]; then go; else plan; fi
