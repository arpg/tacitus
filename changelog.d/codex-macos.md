- **Codex can do the work on a Mac, as it can on Linux.** Setup asks
  "Claude or Codex" there too when your Mac has Codex, and `bash
  deploy/enable-codex.sh` copies your Codex (from npm, Homebrew or its own
  installer) to the assistant's account and signs that account in with a
  code. Before the sign-in it shows that Codex keeps a command inside its
  own folder and off the network. A Codex that does not pass is not
  installed. Run the step again to update Codex: the Codex the assistant
  had stays only when it passes the same check, else it is removed too, and
  the step names the command that puts Claude back. The doctor repeats the
  check (`codex: sandbox`). On Linux, the same step no longer stops halfway when
  your Codex settings name no model.
