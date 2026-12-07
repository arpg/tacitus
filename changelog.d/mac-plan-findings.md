- **The root step on a healthy Mac ends cleanly and says what it checked.**
  `sudo bash deploy/apply-host.sh` no longer lists the process check as a
  step to do by hand on a Mac (macOS has no `/proc`), so a run on a Mac
  with nothing to do exits 0. With `--plan`, an install whose root steps
  are all done lists each step as done, on Linux and macOS. Under "Not
  available on macOS yet", each line says what the audit found, and the
  note under them no longer points at a step that is not on the screen.
  A hardening line about the services themselves is now a step by hand
  on a Mac, with its Mac fix (`deploy/macos/install-services.sh`).
