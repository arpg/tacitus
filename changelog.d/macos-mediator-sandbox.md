- **On a Mac the mail mediator now runs in a sandbox, and on both systems it can no longer change what your other services trust.**
  The mediator holds your mail tokens, so a fault in it, or in a tool it
  runs, could reach much of what you can. On a Mac it now writes only
  under the assistant's home, `/tmp`, its staging folder and your private
  Tacitus folder, and there not the files your other services load (their
  settings, the chat's store, the plugins); it cannot read your keychains,
  `~/.ssh`, `~/.gnupg`, browser profiles or cloud logins, start a launchd
  job or send an Apple Event. Linux's mediator gets the same read-only
  files and hidden logins. Its network stays open on both. On a Mac the
  root step checks the mediator still answers inside its sandbox and
  moves it back out, saying so, when it does not; the doctor asks the same.
  An existing Mac gets it from the next `sudo bash deploy/apply-host.sh`.
