- **The chat bot's message turn is cut into five phases, and nothing it
  does changes.** `handle_message_async`, the bot's 1,600-line handler of a
  message, is now the gate, the session and lane, the prompt, the run and
  what follows the run, each a function in its own module under
  `preprocessor/chatbot/`, with the state they share on a `TurnState`;
  `ea-chat-bot.py` goes from 3,825 lines to 2,510. Before the cut, a
  recorder (`tests/turn_harness.py`) wrote down what the turn does in 166
  cases that take every branch of it; the turn does the same, byte for
  byte, after each step. `docs/dev/bot-split.md` has the record.
