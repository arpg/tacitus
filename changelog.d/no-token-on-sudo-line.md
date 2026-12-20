- **The assistant's Claude token never shows in the computer's process
  list.** When the assistant service's environment held a copy of the
  assistant account's Claude token, the side calls (the hosted text calls,
  the judges, the tuning runs) put it on a `sudo` command line, where
  other accounts on the computer could read it while the call ran. No call
  passes a login now: every one signs in from the assistant account's own
  settings, as chat turns already did. A copy in `bot.env` or `secrets.env`
  is not used; delete it (docs/macos-claude-binary.md).
