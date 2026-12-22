- **On Linux the mail helper can no longer reach your other programs or your login session.** The mail
  mediator runs as you, inside a sandbox of read-only mounts. Two ways led past the mounts: through another
  of your running programs, and through the sockets of your login session (the session bus, key agents,
  terminal multiplexers). Its AppArmor profile now refuses both (a socket by its path), and the unit hides `/run/user` and, on
  systemd 257 or later, gives the mediator a process list of its own. Run `sudo bash
  deploy/harden-permissions.sh` once to get it; it restarts the chat bot and the mediator.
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
