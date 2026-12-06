#!/usr/bin/env bash
# The old name of deploy/enable-codex.sh, kept so that a script, plugin or cron line
# outside the repository that runs it keeps working. It runs the new
# script with the same arguments.
exec bash "$(dirname "${BASH_SOURCE[0]}")/enable-codex.sh" "$@"
