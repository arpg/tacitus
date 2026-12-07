- **The chat bot's code starts to come apart into modules, and nothing it
  does changes.** About 4,300 lines of `ea-chat-bot.py` move, unchanged,
  into nine modules under `preprocessor/chatbot/`: the scheduler trace,
  the turns running now, running Claude as the resident, what a turn's
  prompt is made of, the confirmation cards, the owner-side event reads,
  the staged-action claims, the reply check and the other arms' turns,
  and the remote briefing's hand-offs. `scripts/dev/bot_split.py` makes
  the move and proves every function is the same; the release check
  compiles the new modules too. `docs/dev/bot-split.md` has the plan for
  the rest.
