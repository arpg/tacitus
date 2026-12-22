- **On Linux the mail helper is kept away from your other programs, and from the sockets of your login
  session and of container daemons that it knows by name.** The mail mediator runs as you, inside a sandbox
  of read-only mounts. Ways led past the mounts: through another of your running programs, through the
  sockets of your login session (the session bus, key agents, terminal multiplexers), and through a daemon
  that a group of yours may open and that acts as root (a container or virtual machine manager). Its AppArmor
  profile now refuses the first, and the others for the sockets it lists by path; the unit hides `/run/user`
  and those daemons' sockets and, on systemd 257 or later, gives the mediator a process list of its own. A
  socket with a name the list does not have, or with no path (the display's), still answers it. Run `sudo
  bash deploy/harden-permissions.sh` once to get it; it restarts the chat bot and the mediator.
- **The mail helper cannot take the place of your web chat's socket.** The socket `tailscale serve` hands
  your web chat's requests to joins the names the mediator's profile holds by path. On a host without the
  profile the doctor says when the name is not guarded.
- **The step that turns the sandbox on says which line stopped the mail helper, and how to go back.** When
  the mediator does not answer in its new sandbox, `harden-permissions.sh` leaves out the new lines in turn,
  keeps the first form in which it answers and names what it left out. The drop-in it replaced stays beside
  the new one, and the step prints the one command that puts it back.
- **The mail helper's guard by path now also works on Ubuntu 22.04 and Debian 12.** The AppArmor profile that
  keeps your settings read-only to the mediator needed AppArmor 4. It has a second form for AppArmor 3, so
  those hosts get the same guard after the same step.
- **On a Linux without AppArmor the doctor says plainly which level the mail helper's guard has.** Fedora and
  RHEL cannot run the profile, so the guard there is the read-only mounts, which a rewrite of a settings file
  lifts until the mediator restarts. The doctor, the boundary audit and the status light now say that with
  the reason, name what is open, and name a fix only when one helps.
- **On Ubuntu 24.04 with a much newer kernel the mail helper gets its unix sockets back.** Under AppArmor 4.0
  with such a kernel the mediator's profile refused it every unix socket (the Tailscale route check for a
  deck, sudo's log line). The same step now tests each form of the profile and uses the one that works.
