- **The status light follows an owner step at once.** After a step that
  changes what the daily safety check looks at (the hardening, the Graph
  gate, mail mediation, the network policy, the auth pin, the process view,
  the ssh and cron denials, the gate sign-in and the Mac forms), the step runs that check once as you. The light shows
  the result within a minute, not at the next daily run. The step says that
  this can take a few minutes, and stops a run after five where it can. A
  check that cannot start, does not finish or does not save its result is
  one line, not "done", and the step keeps its own result.
