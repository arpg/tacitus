- **Names in the code say the chat where they mean the chat.** Modules,
  briefing keys and log lines that said Slack for what every chat front
  end uses now say chat, and the Codex harness is
  `preprocessor/codex_harness.py`, set up with `deploy/enable-codex.sh`.
  The old module paths and the old script name still work, and nothing
  changes in your config, crontab or state files.
