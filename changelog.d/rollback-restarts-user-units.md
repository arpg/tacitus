- **A rollback or a manual restart also restarts the tool gateway and the dashboard.** After
  `update.py rollback` or `update.py restart` is healthy, both user units move to the code
  that runs now; a failed restart is one warning and the exit code stays the same.
