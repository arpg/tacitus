- **On a Mac the mail mediator now runs in a sandbox, as it does on Linux.**
  The mediator holds your mail tokens, so a fault in it, or in a tool it
  runs, could write anywhere you can. It now writes only to the
  assistant's home, `/tmp`, your private Tacitus folder and its staging
  folder, and cannot read your `~/.ssh` or `~/.gnupg`. It stops rather
  than run without its sandbox profile, and the doctor names the profile.
  An existing Mac gets it from the next `sudo bash deploy/apply-host.sh`.
