- **Codex can do the work on a Mac, as it can on Linux.** Setup asks
  "Claude or Codex" there too when your Mac has Codex, and `bash
  deploy/enable-codex.sh` copies your Codex (from npm, Homebrew or its own
  installer) to the assistant's account and signs that account in with a
  code. Before the sign-in it shows that Codex keeps a command inside its
  own folder and off the network. A Codex that does not pass is not
  installed, and Ctrl-C before that point changes nothing. Run the step again
  to update Codex. When the new one does not pass, the Codex the assistant
  had is checked too: it is removed when a command got out of its sandbox,
  else it stays with its settings, and the step prints the full command that
  gives the work to Claude. The doctor repeats the check (`codex: sandbox`),
  and says so when a task is set to Codex and the assistant has none. On Linux, the same step no longer stops halfway when
  your Codex settings name no model.
