- **The weekly release tests can try again when a usage limit has reset.**
  `tests/release/run_weekly.sh --if-limited` (for an hourly cron line, listed
  in docs/EVAL.md) runs the suite again only when the last full run was
  stopped by a limit and that limit is over. It says nothing otherwise, runs
  once per reset and posts no second "could not run" line.
