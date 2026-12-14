- **A hosted Claude call keeps its prompt out of the process list.**
  The mail extraction and the mail tagger's Claude calls pass their prompt
  on standard input instead of on the command line, where another user on
  the machine could read mail-derived text.
