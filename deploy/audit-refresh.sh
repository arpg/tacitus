# shellcheck shell=bash
# audit-refresh.sh: the root steps that change what the daily boundary audit
# checks end by running that audit once, as the owner. Sourced by
# deploy/apply-host.sh, deploy/harden-permissions.sh, deploy/enable-graph-gate.sh,
# deploy/enable-mail-mediation.sh, deploy/enable-resident-netpolicy.sh,
# deploy/pin-auth-dir.sh, deploy/stage-proc-hidepid.sh and
# deploy/macos/resident-netpolicy.sh; it defines functions only and changes
# nothing when sourced.
#
# The status light's "boundary" condition follows the state file the audit
# writes (scripts/boundary-audit.py, a run without --dry-run). Without this
# run the light keeps the old warning after a step has fixed it, until the
# next daily run.
#
# * The run is the owner's, as the daily run is: `sudo -u OWNER -H`, the
#   owner's own python, the owner's home. Root writes nothing in the owner's
#   space: the log is opened by the owner's own shell.
# * It is never fatal. A run that cannot start says so in one line and the
#   step keeps its own exit status. A run that crashed, or ended without saving
#   its state file, says so too: the audit's exit 1 alone cannot tell it from
#   a check that fails.
# * It is bounded: where the timeout command exists, a run that takes longer
#   than five minutes is stopped and says so. --foreground keeps the run in the
#   terminal's group, so Ctrl-C still reaches it.
# * A step that runs under deploy/apply-host.sh sets EA_AUDIT_REFRESH=later:
#   apply-host.sh runs the audit once after the last step, so the owner gets
#   one chat post for the end state and none for each step between.
# * A step runs it on every path that changes what the audit checks, and that
#   includes --rollback (a rollback opens what the step closed). --status,
#   --print and --plan change nothing and run no audit.

# audit_refresh OWNER CODE: OWNER is the account that owns the install, CODE the
# checkout (or the code tree) that holds scripts/boundary-audit.py.
audit_refresh() {
  local owner="${1:-${SUDO_USER:-}}" code="${2:-}" home py log state start rc=0
  [ "${EA_AUDIT_REFRESH:-}" = later ] && return 0
  case "$owner" in
    ''|root|*[!A-Za-z0-9._-]*)
      echo "[audit] no owner account known: run  python3 $code/scripts/boundary-audit.py  yourself, so the status light follows this step" >&2
      return 0 ;;
  esac
  if [ ! -f "$code/scripts/boundary-audit.py" ]; then
    echo "[audit] $code/scripts/boundary-audit.py is missing, so the status light follows the next daily audit" >&2
    return 0
  fi
  home="$(eval echo ~"$owner")"
  py=/usr/bin/python3
  [ -x "$home/.local/share/ea-system/bin/python3" ] && py="$home/.local/share/ea-system/bin/python3"
  log="$home/.ea-private/logs/boundary-audit.log"
  [ -d "$home/.ea-private/logs" ] || log=/dev/null
  state="$home/.local/state/ea-boundary-audit/state.json"
  start="$(date +%s)"
  echo "[audit] running the boundary audit as $owner, so the status light follows this step (it can take a few minutes)"
  # The owner's shell opens the log, never root: the file is the owner's.
  sudo -u "$owner" -H sh -c 'exec >>"$0" 2>&1; command -v timeout >/dev/null && exec timeout --foreground -k 10 300 "$@"; exec "$@"' \
    "$log" "$py" "$code/scripts/boundary-audit.py" || rc=$?
  # Exit 1 is both "a check fails" and a crash, so a run counts only when it
  # saved its state file after it started: the file the status light follows.
  case "$rc" in
    0|1) sudo -u "$owner" -H "$py" -c 'import os, sys; sys.exit(0 if os.path.getmtime(sys.argv[1]) >= float(sys.argv[2]) else 1)' "$state" "$start" 2>/dev/null || rc=3 ;;
  esac
  case "$rc" in
    0|1) echo "[audit] done; the light shows the result within a minute$([ "$log" = /dev/null ] || echo "; its table is in $log")" ;;
    3)   echo "[audit] the audit did not save its result, so the light still shows the old one$([ "$log" = /dev/null ] || echo "; see $log"). To try again, run  python3 $code/scripts/boundary-audit.py  yourself" >&2 ;;
    124|137) echo "[audit] the audit did not finish and was stopped, so the light still shows the old result: run  python3 $code/scripts/boundary-audit.py  yourself" >&2 ;;
    *)   echo "[audit] the audit did not run (status $rc): run  python3 $code/scripts/boundary-audit.py  yourself" >&2 ;;
  esac
  return 0
}
