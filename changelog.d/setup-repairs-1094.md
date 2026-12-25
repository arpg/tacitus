- **Setup no longer discards a settings file it cannot parse.** It keeps the
  old file beside the new one as `<name>.damaged-<time>` and says so in one
  line, in the terminal and on the setup page. When the damaged file is
  `ea-config.json`, the assistant stays paused and its policy switches stay
  off until you turn them on with `policy_switches.py` (#1097).
- **The setup skill signs in to Outlook on the web after the root step.** The
  sign-in is then made where the assistant's own jobs read it, and a setup
  that stops halfway goes on from the same place (#1094).
- **The doctor says when your login is older than the root step.** It prints
  one line that says to log out and log in again, in place of a list of
  settings it calls missing (#1096).
