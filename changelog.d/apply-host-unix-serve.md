- **The root step no longer points the web chat back at the weaker sign-in.**
  On Linux `deploy/apply-host.sh` now counts a `tailscale serve` route to
  the chat's private socket as done, and a new install gets that route
  (after the services start, which make the socket). A route to the chat
  that is there already stays as it is, and every run says so in one
  line when it is not on the chat's own socket. Before, a host that had
  moved to the socket was read as not done and moved back to TCP. Setup
  prints the socket line on Linux and the TCP line on a Mac, and says
  why.
- **The root step checks which route `tailscale serve` has, and gives it only a socket path that is yours alone.**
  It reads the handler on the chat's own HTTPS port and path. A socket
  of yours that is not the chat's is left with a warning. A socket in
  the assistant's space, one that is not there, a target that is not
  the chat, or a route with Funnel on fails the step, which names it and
  changes nothing. A status that cannot be read is no longer taken for
  "no route", and only a Tailscale too old for socket targets gets the
  TCP route, with a result that says so. The socket path comes from your
  private `chat.json`; a store or socket path in a folder another
  account can open is refused, and a path you set is typed back on the
  one screen.
- **The hardening keeps a copy of a unit drop-in it changes, and runs from `/opt/ea-system` on an install with updates off.**
  When `deploy/harden-permissions.sh` changes the chat bot's or the mail
  mediator's drop-in, the one it replaces stays beside it as
  `harden.conf.before-<date>-<time>` and the run prints the commands
  that put it back, also when it stops part-way; the newest three
  copies stay. Started from a plain `/opt/ea-system` with no git data,
  it checks that the folder is yours alone, names the commit there,
  leaves the code as it is, says that new code comes from a run in your
  checkout, and does the rest; before, it stopped at its first step.
