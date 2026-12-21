- **On a Mac, the scheduled jobs run.** cron there gives each job
  `PATH=/usr/bin:/bin`, whose `python3` is Apple's 3.9, too old to run
  them, so every scheduled job failed: the briefings, the ledger upkeep and
  the deferred sends among them. `scripts/install/setup.sh` now starts its
  crontab block on a Mac with a `PATH` line that names the Python
  `install.sh` recorded. On an existing Mac, `sudo bash deploy/apply-host.sh`
  writes the block again; the doctor's `crontab: python3 for the jobs`
  check says which Python the jobs get.
- **On a Mac, scheduled plugins run.** macOS has no `timeout` command, so
  every plugin's run ended with "Claude invocation failed (rc=127)".
  `run-plugin.sh` now bounds the run with `scripts/run-bounded.py` where
  `timeout` is missing, with the same "timed out" message when it runs
  long.
