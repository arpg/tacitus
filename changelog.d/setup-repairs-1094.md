- **Setup no longer discards a settings file it cannot parse.** It keeps the
  old file beside the new one as `<name>.damaged-<time>` and says so in one
  line, in the terminal and on the setup page. When the damaged file is
  `ea-config.json`, the mode is `reviewer` until you choose one, and the
  assistant stays paused with its policy switches off until you turn them on
  with `policy_switches.py`. `scripts/install/setup.sh` does the same
  (#1097, #1109).
- **The setup skill signs in to Outlook on the web after the root step.** The
  sign-in is then made where the assistant's own jobs read it, and a setup
  that stops halfway goes on from the same place. Its last step tests that
  the assistant cannot read the new token (#1094).
- **The doctor says when your login is older than the root step.** It prints
  one line that says to log out and log in again, in place of a list of
  settings it calls missing (#1096).
