- **The macOS Claude login notes say where ea-bot's token is read and to
  keep one copy.** The token in ea-bot's `.claude/settings.json` wins; a
  copy in `bot.env` or `secrets.env` reaches only the Claude calls the bot
  makes outside a chat turn, and `.env.secrets` is not read for it.
