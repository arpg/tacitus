- **A new web-chat install no longer logs Slack warnings.** The first
  start skips the Slack channel-privacy check on the web chat, and the
  log is `chat-bot.log`. An install that already has `slack-bot.log`
  keeps writing to it, and the doctor, the sentinel and the update check
  read whichever file is in use.
