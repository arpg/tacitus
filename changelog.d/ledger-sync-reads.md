- **The check that closes items you archive can read your inbox once a run
  instead of once for each open item.** It asked your mailbox about every
  open item's mail every 15 minutes, about 3,000 requests a day for two
  dozen items. Its lighter way lists the whole inbox once (two requests),
  answers the items whose mail is in it, leaves alone the items no answer
  could change, and reads only the rest; once a day it reads every item
  as before. It decides nothing yet: each run still reads every item and
  only compares, and Home's first visit of a week says how often the two
  ways disagreed. `ledger_sync.py reads --set listing` makes the lighter
  way decide (docs/RUNBOOK.md, "The ledger sync's reads"). Outlook and
  Gmail.
