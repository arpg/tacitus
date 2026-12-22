- **On a Mac your phone can sign in to the web chat through Tailscale, with
  no pairing.** With Tailscale's standalone app, or Homebrew's `tailscaled`
  started with sudo, a browser on another device of your tailnet opens the
  chat as you once the root step for the assistant's network limit has run
  (`sudo bash deploy/enable-resident-netpolicy.sh`), as on Linux. The bot
  reads the Mac's own list of network connections to check that the
  request came from Tailscale itself, and refuses the same sign-in from
  any other program on the Mac. The App Store Tailscale app runs as you,
  so with it each browser still pairs once with the token; the doctor's
  `web chat: Tailscale sign-in` row says which applies and the fix.
- **On a Mac the assistant's account can no longer use Tailscale's local
  controls.** The root step for its network limit now also denies it the
  Tailscale app's token files and the open-source daemon's control
  socket, puts the deny back every minute when Tailscale makes new ones,
  and records that it holds; the boundary audit's `tailscaled:` line
  checks it, and `--rollback` removes it.
