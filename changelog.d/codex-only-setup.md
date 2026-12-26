- **You can install Tacitus with Codex alone, with Claude alone or with
  both.** `./install.sh` sees which one you have and asks only when it
  cannot tell (`--models claude`, `codex` or `both` says it for you). With
  Codex alone the assistant gets no Claude Code, no step asks for a Claude
  login, and Codex does the work from the start. With Claude alone setup is
  the same as before.
- **Setup says what you do not get with Codex alone, before it installs
  anything.** It also says why you sign in to Codex twice: once for the
  Codex in your own account, which sorts your mail, and once for the
  assistant's own. The same list is in docs/SETUP.md, "Claude or Codex".
- **One command adds the other AI later.** `bash
  scripts/install/ea-bot-token.sh` adds Claude, and `bash
  deploy/enable-codex.sh` adds Codex. The choice then appears in Settings,
  and the AI that does the work stays the same until you change it. When
  you picked both, the one you gave the work to takes it once it is signed
  in.
- **Each command setup shows works where you are.** After a start from the
  web it is the web command, `npm` gets `sudo` only when the computer needs
  it, and the Codex sign-in has its form for a computer without a screen.
- **A Claude that nobody ever signed in to does not count as set up.** When
  you pick Codex alone, setup records that, so the health check and
  Settings name only what works. A Claude that has a sign-in stays as it is.
- **The health check's repair lines follow the AI you picked.** With no AI
  signed in yet, it names the command for yours.
- **The Codex step works on a Mac that has the assistant's firewall.** The
  check of Codex's sandbox uses a port that the firewall leaves open to the
  assistant, so it gives an answer in place of "cannot tell".
- **The Codex step works with a Codex you only just signed in to.** It does
  not stop when your own Codex has no settings file yet.
