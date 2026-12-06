- **A Mac install has one root step too.** `sudo bash
  deploy/apply-host.sh` now takes the macOS order on a Mac: the service
  account, the install overlay, ea-bot's Claude login, the web chat's
  address on your tailnet, the services as LaunchDaemons, mail mediation
  and the cron lines, behind the same one screen of values as on Linux,
  each only when its check finds it missing. A Mac install now has the
  Linux counts: seven steps for `assistant` and `collaborator` (was
  eleven) and six for `reviewer` (was nine), one of which asks for your
  password (was four, or three for `reviewer`). The ea-bot token login no
  longer stops at its first line on a Mac.
