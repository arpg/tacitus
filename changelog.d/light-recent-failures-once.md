- **The status light no longer says "A scheduled job failed" for a run that recovered.**
  A failed morning briefing already shows as a missing briefing, and a retry
  that posted it leaves nothing to report. The light keeps this notice only for
  a failed-attempt file, which no other check sees. The sentinel's own alert
  and log are as before.
