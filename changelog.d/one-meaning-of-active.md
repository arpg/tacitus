- **Active now no longer lists a finished thread.** A thread whose state is
  done, or whose last line is your own message or an answered card's status,
  stays out of Active now even with a message in the last day. A thread that
  waits on you, one with a running turn, and an older open thread the
  assistant answered last are listed. The bot and the app read one rule
  (`activity.py`), so the strip's count, its list and the narrowed list agree.
