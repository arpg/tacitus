- **The macOS install check keeps the lines of a step that failed early.** When
  the root step of the install check reports a failed unit, the report holds
  that unit's own first and last lines as well as the end of the whole run.
- **No test can reach the host's Tailscale or systemd.** The test guard
  refuses the host's `tailscale` as it refuses `systemctl`, and a script that
  loads the web chat's Tailscale reader from its file gets the same stand-in
  readers as one that imports it.
