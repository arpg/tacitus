- **The conversation list's filter finds a thread by any of its messages.**
  The filter above a channel's threads read only a thread's title, first
  message and latest reply, so a word from a message in between (a card
  too) showed "Nothing here has those words." It now asks the search index
  for each word it does not find in those three.
- **The remote model's report says what kind of errors it counted.** The
  Mail line splits its extraction errors into mail read, breaker open,
  endpoint, frozen setup, extraction code and model answer, counts only. An
  error from code outside the frozen setup no longer says "frozen setup
  failed".
