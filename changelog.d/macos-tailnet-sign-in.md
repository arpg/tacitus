- **On a Mac your phone signs in to the web chat through Tailscale, with no
  pairing.** With Tailscale's standalone app, or Homebrew's `tailscaled`
  started with sudo, a browser on your tailnet now opens the chat as you,
  as on Linux. The bot reads the Mac's own list of network connections to
  check that the request came from Tailscale itself, and refuses the same
  sign-in from any other program on the Mac. The App Store Tailscale app
  runs as you, so with it each browser still pairs once with the token;
  the doctor's `web chat: sign-in` row names the Tailscale it finds.
