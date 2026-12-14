- **Old scratch files in the assistant's folders can be tidied, and you see
  the count before anything goes.** Each day after the log rotation,
  Tacitus counts the scratch files it no longer needs in `~/.ea/state`
  and `~/.ea/logs`: email briefs and body files older than 30 days, poll
  answer lists, review copies, the run tables of past days. It only
  reports until you run `state_tidy.py set apply`; then each email or
  document file goes into a monthly archive kept six months, and is
  removed after. A name it does not know is never touched. The work runs
  as the assistant's own user (docs/SETUP.md, "Old scratch files").
- **The closure check's near-miss log moved to your private log folder.**
  The daily log rotation now keeps it in bounds; the copy in the shared
  log folder goes with the tidy.
