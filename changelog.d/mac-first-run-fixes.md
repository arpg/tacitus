- **A new install's first briefing runs.** Setup wrote the file of seen
  messages in a shape the briefing refused, so the first briefing of every
  install that setup made stopped at once. Setup now writes the shape the
  briefing reads, and the briefing reads the old shape as empty.
- **The Mac root step finishes on a new Mac.** It turns mail mediation on
  for real (the switch was never written and the step still said it was
  on), installs the cron lines without starting a sign-in in the middle of
  the root step, and reads the boundary audit when a check fails instead
  of saying the audit did not run. The doctor's fix for ea-bot's Claude
  login on a Mac names the token login that lasts there.
- **A Mac install has a page of its own.** docs/install-macos.md is the Mac
  path one step at a time: what you type, what you should see, and what to
  do when you see something else.
