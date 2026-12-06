- **The background jobs list your inbox once a tick instead of once each.**
  The mail tagger, the admissions sweep and the intake, urgent-mail and
  meeting-request checks used to list the same inbox one after another,
  up to eight times in one minute. Now the first job of a minute lists it
  and the others take that listing, unless it is too old for them or
  something moved mail after it. Every job still decides what it decided
  before, and runs on its own when no listing can be shared. The
  deferred-send check and the quiet-hours flush stop at once when their
  queue is empty. Your cron lines need no change.
