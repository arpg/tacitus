- **Running setup again no longer doubles the cron comments or drops a hand-added line.**
  `setup.sh` writes its cron lines between a begin and an end marker and
  replaces that block whole on a re-run. A line you added yourself,
  such as the admissions digest, stays. A crontab from before the markers
  loses its old block once, and keeps the admissions digest line. The
  lines it writes are the same.
