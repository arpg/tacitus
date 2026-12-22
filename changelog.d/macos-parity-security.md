- **On a Mac, the assistant account can no longer schedule a job of its own.**
  The Mac's own cron deny file did not name it, so it could install a
  crontab. `sudo bash deploy/apply-host.sh` now runs
  `deploy/deny-resident-cron.sh`, which adds it to the cron and `at` deny
  files in `/usr/lib/cron` and removes a crontab it has (a copy goes to
  your private folder). The daily audit checks those files on a Mac, and
  its launchd agents where Linux has user units.
- **On a Mac, the root step refuses an ssh login as the assistant account.**
  It runs `deploy/ssh-deny-resident.sh` there too, whose `DenyUsers`
  drop-in macOS's sshd reads, whatever Remote Login allows.
- **On a Mac, the audit says plainly that the token folder cannot be
  pinned.** The line was a PASS there. It is now a warning listed under
  "Not available on macOS yet": the assistant account can rename the
  folder aside, which stops mail until it is back and plants nothing. The
  root step still ends without a failure on such lines.
- **On a Mac, the confined PDF reader no longer reads Homebrew's data and
  settings folders.** It read all of `/opt/homebrew`, `var/` and `etc/`
  included; now, as on Linux, only programs, libraries and the font and
  poppler settings.
- **The scheduled runs no longer put the Graph client secret on a command
  line.** With mail mediation off, `run-agent.sh` passed it to the
  assistant's run as an argument, which every local account can read; it
  now passes the path of the assistant's own copy, as the chat turns do.
- **On a Mac, an owner process checks that the ledger it opened is the
  file it checked.** The check read `/proc` and was skipped on a Mac.
- **docs/dev/macos-parity.md lists every difference between a Linux and a
  Mac install**, with how far each is shown to work and the issue that
  holds the open work.
