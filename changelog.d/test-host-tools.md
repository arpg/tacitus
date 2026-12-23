- **The macOS install check keeps the lines of a step that failed early.** When
  the root step of the install check reports a failed unit, the report holds
  each failed unit's own first and last lines, the earliest unit first, as well
  as the end of the whole run.
- **A test cannot run the host's Tailscale or systemd tools.** The test guard
  refuses the host's `tailscale` (also the Mac app's `Tailscale`, whatever the
  capitalisation) as it refuses `systemctl`, and a script that loads the web
  chat's Tailscale reader from its file gets the same stand-in readers as one
  that imports it. The stand-in readers cover the test's own process; a child
  process relies on the guard.
