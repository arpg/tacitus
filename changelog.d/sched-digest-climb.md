- **The short scheduling rules now do as well as the full ones.** With
  `scheduling_digest` on, a scheduling request carries a short text in
  place of the whole rules file. That text now covers a weekday that does
  not match its date, a booking link someone sent, an offered time that is
  taken, a calendar that did not load, and a person who is hard to
  reschedule. On 24 new test requests it made no serious mistake, matched
  the full rules, and the request carried about a third less text.
