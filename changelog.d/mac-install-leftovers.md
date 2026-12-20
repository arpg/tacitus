- **The install's "steps that are yours" line adds up.** `install.sh` says
  that some steps need more than one thing, so its counts overlap and do not
  sum to the total, and `./install.sh --check` prints the line even when a
  prerequisite is missing.
- **A briefing with no Outlook sign-in yet says so in one line.** It prints
  "No Outlook sign-in yet" and the command to run, with no traceback; a
  sign-in Microsoft refuses prints Microsoft's reason on one line and the
  setup section.
- **The doctor fails a new install that has no crontab.** It names the fix:
  the root step, or `setup.sh --install-cron`.
- **The doctor stops warning about answers setup asks later.** An empty role
  or department, and a reimbursement file setup left off, pass the config
  check; a placeholder in a question setup did ask still fails.
- **On a Mac the briefing run starts clean.** The hops to the assistant's
  account start in `/`, so no "getcwd" lines print.
- **On a Mac the assistant account's home is closed to other users.** The
  root step sets it to 750 and checks it, and the doctor warns on a home that
  is open to others.
- **The Mac root step picks a Python the requirements support.** It skips
  Homebrew's newest Python when it is above 3.14, and names
  `brew install python@3.12` when none fits.
- **SETUP.md says where a Mac install's Python packages go,** and pip stops
  printing the "not on PATH" script warnings.
- **A new install's Home and case lists log no warning for tables not made
  yet.** A database with its tables that fails to read still warns.
- **The test wall runs with its own Python first on PATH,** so a Mac
  contributor's run no longer fails on scripts that call a bare `python3`.
