- **More of your private settings are read-only to the part of Tacitus that handles your mail.**
  The mail mediator runs in a sandbox that keeps the files your other
  services trust read-only to it. That list now also holds the update
  settings, the mail account settings and your other private settings,
  the record of your own words, the stores behind the chat's cards and
  the work the chat carries on with after a restart or a failed turn.
  Linux and macOS hold the same list. An update alone does not change
  the sandbox: run `sudo bash deploy/apply-host.sh` once, on a Mac too
  (or `sudo bash deploy/harden-permissions.sh` on Linux, `sudo bash
  deploy/macos/install-services.sh` on a Mac). Until then the doctor
  says the sandbox is from an older list, now on a Mac as well.
