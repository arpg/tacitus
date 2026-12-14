- **The chat bot's handlers and pollers come out of its main file, and
  nothing it does changes.** About 4,100 more lines of `ea-chat-bot.py`
  move, unchanged, into twelve modules under `preprocessor/chatbot/`: the
  draft edit handlers, App Home, project rooms, plugin and publish cards,
  quick answers, the draft sweeps and the rest of what the bot answers in
  code; 59 of its 62 button and event handlers now live in those modules.
  `scripts/dev/bot_split.py check` now proves a move commit by commit and
  the wiring in every commit, so a later fix to a moved function no longer
  shows as a difference. `docs/dev/bot-split.md` has the record and the
  plan for the rest.
