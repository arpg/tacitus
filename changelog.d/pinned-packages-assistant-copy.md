- **A package an update installs from a release's signed list now reaches the assistant's own tool calls too.**
  The assistant's account runs its tools on its own Python environment,
  which the update's package folder was not for, so a tool that needed
  the new package failed there until you ran a command. The update now
  fills a second folder of the release for that environment, from the
  same signed list with the same checks, and only the assistant's
  processes take it, read only. It never holds an update; when it
  cannot fill the folder, the doctor's `ea-bot: packages` row says
  which packages are missing and why. An install with the Graph gate
  shows one doctor line to refresh the gate's copy of the code
  (`sudo bash deploy/enable-graph-gate.sh --update`); the gate works
  as before until then. The `ea-bot: packages` row now also counts
  the `>=` floors of `requirements.txt`, so it can turn from PASS to
  WARN on an install whose assistant environment holds a package in a
  version older than its floor; the row names the packages, the
  command, and the account that holds the environment when that is not
  the assistant's. When the fill fails for the assistant (the index
  was unreachable, the time ran out), the release installs and the
  fill is not tried again until the next release; the row says why.
