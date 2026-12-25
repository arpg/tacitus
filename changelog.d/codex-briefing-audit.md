- **A briefing that Codex writes gets the same checks as one that Claude writes.**
  A text that is no report gets one more run on Codex, with the reason. An
  item that the briefing calls open and that your records or mail say is
  done is corrected before the briefing arrives. The model that you chose
  for reviews in Settings makes both parts of that correction. When it
  cannot answer, the other hosted model is asked once, and with no answer
  the briefing arrives as it was written.
- **When Codex cannot run a briefing, one plain line says why.**
  "Codex hit a usage limit. Codex says to try again at 5:05 PM. Wait until
  the limit resets, then ask for it again in chat." The program's own error text stays in the run log. A usage limit or
  a missing sign-in is not tried a second time; a service that is too busy
  for a moment is.
- **A list digest that Codex could not write leaves its mail for the next run.**
  Such a run counted as posted, and the lists' mail was filed away unread.
- **Settings is the only place that chooses Codex for scheduled runs.**
  `run-agent.sh` no longer reads `EA_HARNESS` and `EA_HARNESS_FORCE`, and it
  asks for no comparison result first. If `EA_HARNESS=codex` is in your
  crontab, choose Codex in Settings in its place; the variable
  chooses nothing, and the run log says so. The comparison tools stay as
  measuring tools.
