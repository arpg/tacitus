- **The status light follows an owner step at once.** After a step that
  changes what the daily safety check looks at (the hardening, the Graph
  gate, mail mediation, the network policy, the auth pin, the process view,
  the ssh and cron denials, the gate sign-in and the Mac forms), the step runs that check once as you. The light shows
  the result within a minute, not at the next daily run. A check that crashes or
  cannot start is one line, not "done", and the step keeps its own result.
