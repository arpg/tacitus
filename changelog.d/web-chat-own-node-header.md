- **A sign-in route into the web chat from the same computer is closed,
  so a browser on the bot's own computer now pairs once with the token.**
  The web chat takes your Tailscale login only for a request from another
  device of your tailnet, such as your phone or laptop. A request that
  starts on the bot's own computer no longer counts as you, whichever
  program sends it. Your other devices sign in as before. A browser on
  the bot's computer enters the pairing token once, as a phone without
  Tailscale does. The chat also checks that a connection is still open
  after it looks up who opened it.
- **The Tailscale sign-in needs Tailscale 1.98 or newer.** With an older
  Tailscale, or one in userspace networking mode, the web chat takes the
  pairing token only, and its 401 says why. The doctor's new `web chat:
  Tailscale sign-in` row shows the version and the upgrade step.
