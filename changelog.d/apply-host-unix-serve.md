- **The root step no longer points the web chat back at the weaker sign-in.**
  On Linux `deploy/apply-host.sh` now counts a `tailscale serve` route to
  the chat's private socket as done, and a new install gets that route
  (after the services start, which make the socket). A route that is
  there already stays as it is, on the socket or over loopback TCP, and
  `--plan` says which it found. Before, a host that had moved to the
  socket was read as not done and moved back to TCP. Setup prints the
  socket line on Linux and the TCP line on a Mac, and says why.
- **The hardening keeps a copy of a unit drop-in it changes, and runs from `/opt/ea-system` on an install with updates off.**
  When `deploy/harden-permissions.sh` changes the chat bot's or the mail
  mediator's drop-in, the one it replaces stays beside it as
  `harden.conf.before-<date>-<time>` and the run prints the commands
  that put it back. Started from a plain `/opt/ea-system` with no git
  data, it leaves the code there as it is, says that new code comes
  from a run in your checkout, and does the rest; before, it stopped at
  its first step.
