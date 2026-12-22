#!/usr/bin/env bash
#
# The weekly release tests (tests/release/run_release.py), for cron.
#
# Runs as the owner: only an owner process can reach the remote endpoint,
# and the Claude runs are this user's own `claude -p`. Skips when the
# prompt-affecting code, the two models and the switch values all match
# the last full run, so a quiet week costs nothing. A red, amber or
# harness verdict goes to the health channel in debug mode; the log keeps
# the report. A measured verdict also goes to the owner's record of
# scheduled runs, which the status light reads in any mode (below).
#
# Usage:
#   tests/release/run_weekly.sh            # cron: skip when unchanged
#   tests/release/run_weekly.sh --force    # run regardless
#   tests/release/run_weekly.sh --if-limited   # hourly cron: run again only when
#                                              # the last run met a usage limit
#                                              # and that limit has reset; it
#                                              # says nothing otherwise
#
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
PRIVATE_DIR="${EA_PRIVATE_DIR:-$HOME/.ea-private}"
LOG_DIR="$PRIVATE_DIR/logs"
mkdir -p "$LOG_DIR"
chmod 700 "$LOG_DIR" 2>/dev/null || true

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }

# The owner's on/off setting: `release_tests_enabled` in
# <EA_PRIVATE_DIR>/evals.json (tests/evals/eval_gates.py), never
# ea-config.json, which the resident writes. A helper that fails reads as
# off.
ENABLED=$(python3 "$REPO_ROOT/tests/evals/eval_gates.py" enabled release || echo "False")
if [[ "$ENABLED" != "True" ]]; then
    [[ "${1:-}" == "--if-limited" ]] || log "Release tests disabled (release_tests_enabled in the owner's evals.json, or an unreadable gate). Skipping."
    exit 0
fi

# The hourly retry of a run a usage limit stopped: nothing to do (and nothing
# logged) until that run's limit has reset; then one run, as the retry.
if [[ "${1:-}" == "--if-limited" ]]; then
    python3 "$SCRIPT_DIR/run_release.py" --retry-due || exit 0
fi

# The bot's Claude default, so the suite tests the model the chat lanes run on.
if [[ -z "${EA_MODEL:-}" && -f "$PRIVATE_DIR/bot.env" ]]; then
    EA_MODEL=$(grep -E '^EA_MODEL=' "$PRIVATE_DIR/bot.env" | tail -1 | cut -d= -f2- | tr -d '"'"'"' ')
    export EA_MODEL
fi

ARGS=(--alert)
if [[ "${1:-}" == "--if-limited" ]]; then
    ARGS+=(--retry)
elif [[ "${1:-}" != "--force" ]]; then
    ARGS+=(--skip-if-unchanged)
fi

# The verdict also goes to the owner's record of scheduled runs
# (preprocessor/scheduled_runs.py, job release-tests), which the status
# light reads in any mode: one red or amber run shows there with its first
# reason, while the post above shows only in debug mode. A green run clears
# it; a harness failure, a run a usage limit stopped (exit 4: one quiet
# line, and the next run tries again), a skipped run or a run that stopped
# before its verdict measured nothing and records nothing.
record_verdict() {
    python3 "$REPO_ROOT/preprocessor/scheduled_runs.py" record --job release-tests \
        --rc "$1" --error "${2:-}" || true
}

# "<verdict>: <its first reason>" for a red or amber verdict this run added
# to the store's runs.jsonl (the bytes past $1), else nothing.
new_verdict() {
    python3 - "$RUNS" "$1" <<'PY' 2>/dev/null || true
import json, sys
try:
    with open(sys.argv[1], "rb") as f:
        f.seek(int(sys.argv[2]))
        lines = f.read().decode("utf-8", "replace").splitlines()
except (OSError, ValueError):
    sys.exit(0)
for line in reversed(lines):
    try:
        run = json.loads(line)
    except ValueError:
        continue
    if isinstance(run, dict) and run.get("verdict") in ("red", "amber"):
        print(f"{run['verdict']}: {(run.get('reasons') or ['no reason kept'])[0]}")
    break
PY
}

RUNS="$PRIVATE_DIR/release-tests/runs.jsonl"
BEFORE=0
[[ -f "$RUNS" ]] && BEFORE=$(wc -c < "$RUNS" | tr -d ' ')

log "Release tests starting (claude ${EA_MODEL:-default})"
python3 "$SCRIPT_DIR/run_release.py" "${ARGS[@]}"
RC=$?
case $RC in
    0) log "Release tests: green."
       record_verdict 0 ;;
    1) VERDICT=$(new_verdict "$BEFORE")
       if [[ -n "$VERDICT" ]]; then
           log "Release tests: red or amber (see the report above; alert sent)."
           record_verdict 1 "$VERDICT"
       else
           log "Release tests: run_release.py exited 1 with no verdict (not recorded)."
       fi ;;
    2) log "Release tests: harness failure (not a regression; alert sent)." ;;
    3) [[ "${1:-}" == "--if-limited" ]] || log "Release tests: skipped." ;;
    4) log "Release tests: could not run, a Claude usage or rate limit stopped them (not recorded; the next run tries again)." ;;
    *) log "Release tests: run_release.py exited $RC." ;;
esac
exit $RC
