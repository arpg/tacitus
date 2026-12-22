- **On Linux the web chat can take your Tailscale sign-in on a private
  socket that only Tailscale itself can open.** The bot now also listens
  on `webchat-serve.sock` in its private folder. Point `tailscale serve`
  at it once (the doctor's `web chat: Tailscale sign-in` row prints the
  command for your install), and the sign-in no longer rests on anything
  a program on the same computer can reach. Until you switch, the chat
  works as before; the doctor and the status light say the sign-in uses
  the weaker way.
- **Over the old route the Tailscale sign-in counts on fewer Tailscale
  releases, unless the assistant's account is kept out of Tailscale.**
  On a release the chat does not list as safe for it, each browser pairs
  once with the token, and the sign-in page names where the token is.
  Switching to the private socket, or running `sudo bash
  deploy/enable-resident-netpolicy.sh` again, brings the sign-in back.
  An install that already used the Tailscale sign-in keeps it for seven
  days after the update, with a red light and a notice that names the
  two steps and the day it stops; a new install starts without it.
- **The root step for the assistant's network limit now also keeps the
  assistant's account out of Tailscale's local controls**, from before
  Tailscale starts each time, and restarts Tailscale once so nothing from
  before stays open (your tailnet drops for a few seconds then); the
  daily safety check tests it. The assistant's deck builds read Tailscale
  through the owner side instead.
- **The drafting and voice review pages check your Tailscale sign-in as
  the web chat does**, so the page's address alone no longer lets a
  program on the computer in; a refused page says why, and the same
  seven days apply.
