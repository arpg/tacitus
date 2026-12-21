- **The nightly self-test no longer calls one case that missed once a job
  that keeps failing.** A case that fails runs again the same night; one
  that passes then is a flake, recorded and never on the status light. A
  case that fails its rerun, or fails on two runs in a row, shows at once
  as "Nightly self-test failed" and names the case. The checks also read
  "I haven't drafted a reply" as the briefing saying it did not reply,
  which three nights had scored as a failure.
- **A Claude usage limit stops the self-tests with one quiet line, not an
  alarm.** The nightly self-test and the weekly release tests stop at the
  first case that meets the five-hour or the weekly limit, say "could not
  run: the usage limit was reached, resets ..." and try again on their
  next run; nothing counts toward a job that keeps failing.
- **Routine reports leave the status light's history in debug mode.** A
  diagnostic report (the remote model's report, the nightly reconcile,
  the self-tests) goes to the health room alone, where debug mode shows
  it, instead of a second copy beside the warnings. The remote model's
  numbers past a limit (failed extractions, minutes lost to its reloads)
  now warn on the light in either mode.
