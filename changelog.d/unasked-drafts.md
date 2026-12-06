- **A reply nobody asked for, to someone at your institution, waits for
  your Draft it.** The morning sweep and the reply queue no longer write
  such a reply on their own. Over six weeks you dropped 5 of 8 of them,
  against 1 of 6 replies outside your institution and none of 6 replies
  about a meeting. The thread shows on the Replies card from its first
  day and on Home, each with Draft it. Replies outside your institution
  and replies about a meeting are drafted as before. `python3
  preprocessor/draft_outcomes.py report` shows how each kind of draft
  ends; `backtest` replays the rule on past weeks.
- **The weekly Home line counts the drafts you did not ask for.** The
  first visit of a week adds one line under the closing line: "Last week
  Tacitus made 5 drafts you did not ask for. You sent 3 and dropped 2."
