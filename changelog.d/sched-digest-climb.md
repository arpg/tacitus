- **The short scheduling rules cover more kinds of request.** With
  `scheduling_digest` on (off by default, in testing), a scheduling
  request carries a short text in place of the whole rules file. That text
  now covers a weekday that does not match its date, a booking link someone
  sent, an offered time that is taken, a calendar that did not load, and a
  person who is hard to reschedule. Only Claude gets the short text: Codex
  made more mistakes with it, so Codex always gets the full rules.
- **A booking link is read again when the choice comes late.** The answer
  now says to read the link again before an invite is staged for a time
  chosen hours after the first read.
- **An override counts in the scheduling patterns however it was logged.**
  A lunch, a Friday or an after-hours time you gave up now counts toward a
  suggested change of your preferences in every case.
