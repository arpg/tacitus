- **A mode gets the same scheduled jobs on a host and in Docker.**
  `scripts/install/setup.sh` and the Docker image's schedule now write
  their lines from one table (`scripts/install/install_plan.py`). The
  calendar reconciler runs in every mode, since a report's meeting times
  come from the solver that reads its mirrors; the quiet-hours flush runs
  in every mode, since the digests and the outbound review post in every
  mode; the intraday intake runs only where there is a chat, since it
  feeds the chat bot; the monthly style run follows drafting in every
  mode, since it also clears the draft copies it reads. In Docker, the
  web chat's nightly backup now runs where the web chat runs. A host
  install keeps its crontab until you run `./scripts/install/setup.sh
  --install-cron` again: a reviewer then gains the reconciler, and a chat
  mode keeps the same lines.
- **An install whose chat is the web chat no longer gets Slack's packages.**
  `slack-bolt` and `slack-sdk` moved from `requirements.txt` to
  `requirements-slack.txt`. Setup's chat question installs them when you
  pick Slack, and `install.sh` and `scripts/install/setup.sh` add them on
  every run while your chat runs on Slack. Nothing is uninstalled, so an
  install that has them keeps them. With the chat on Slack and the
  packages missing, the doctor's `slack: packages` row and the chat
  senders give one line with the command that installs them.
