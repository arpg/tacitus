- **More of the chat bot's code comes apart into modules, and nothing it
  does changes.** About 3,800 more lines of `ea-chat-bot.py` move,
  unchanged, into six modules under `preprocessor/chatbot/`: the
  owner-private store paths, work cases, the Replies card and Home's
  items with their notes, the proactive scheduling dialogue, the resident
  router with the watchdog, and the watcher of documents under review.
  Their buttons keep their handlers, registered in the same order as
  before. `scripts/dev/bot_split.py` makes the move and proves every
  function is the same; `docs/dev/bot-split.md` has the record and the
  plan for the rest.
