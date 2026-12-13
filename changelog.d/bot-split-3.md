- **The rest of sending an email comes out of the chat bot's main file,
  and nothing it does changes.** About 4,200 more lines of
  `ea-chat-bot.py` move, unchanged, into seven modules under
  `preprocessor/chatbot/`: the Send and Schedule cards, the Create,
  Reschedule and Delete cards, send execution with the passkey for a
  send, close proposals, the draft-confirmation registry, the posting of
  what a turn staged, and the calendar presses. The file-drop and
  transcript buttons' handlers move into their own modules. Every button
  keeps its handler, registered in the same order. `scripts/dev/bot_split.py`
  makes the move and proves it; `docs/dev/bot-split.md` has the record
  and the plan for the rest.
