- **A phone or browser pairs with a one-time code from a QR code.** Run
  `python3 scripts/webchat-pair.py` in a terminal on the bot's computer, or
  open Settings, then Pair a browser, in a browser already signed in. It
  shows a QR code and a link that pair one phone or browser, once, within
  ten minutes; scanning it signs that browser in and spends the code. The
  long-lived pairing token keeps working as before.
- **On a Mac the web chat checks Tailscale's own connection, and takes
  the Tailscale sign-in only on a release it lists as safe.** The bot
  reads the Mac's list of network connections to check that the request
  came from Tailscale itself, and refuses the same sign-in from any other
  program. On today's Tailscale releases every browser on a Mac pairs once
  with a code; when a release joins the list, the sign-in starts to count
  with no further step. The doctor's `web chat: Tailscale sign-in` row
  says which applies, and why.
- **On a Mac the assistant's account is denied direct access to
  Tailscale's local controls.** The root step for its network limit now
  also denies it the Tailscale app's folder, with entries that new files
  there inherit, and the open-source daemon's control socket, puts the
  deny back every minute, and records that it holds; the boundary audit
  checks it and `--rollback` removes it. This is defence in depth: the
  web chat's sign-in does not rest on it.
