- **The context export keeps its prompt out of the process list.** The
  bot's export call passes the briefing prompt on standard input, as the
  other hosted calls do, so another login on the machine cannot read it.
