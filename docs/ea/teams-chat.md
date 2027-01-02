# Teams chat

Teams chats are read and written with `graph_actions.py`, not
`mail_actions.py`. Teams meetings are calendar work (`scheduling.md`).

## Read

Read `recent_teams_dms` in the briefing first. For a wider window:

```bash
python3 /home/ea-bot/ea-system/preprocessor/graph_actions.py get-teams-chats --days <N>
```

Each chat has `chat_id`, `chat_type` (`oneOnOne` or `group`),
`display_name` and `email` (1:1 only). Each message has its whole text in
`body`. Take a `chat_id` only from these results or the briefing; never
guess one. `"status": "unavailable"` means that the app has no Chat.Read
consent: say so, and do not start a sign-in. Team channels cannot be read.

## Send: the user's button only

Write `~/.ea/state/pending-teams-chat.json` with one message, in the user's
voice and as plain text:

- in an existing chat: `{"chat_id": "<id>", "body": "<message>"}`. A
  message in a group chat goes to everyone in it.
- to one person, with or without a chat yet:
  `{"email": "<their work address>", "body": "<message>"}`.

The bot reads from Microsoft who is in the chat, posts a card with those
people and the whole text, and sends only when the user presses Send. Your
part ends with the file. To change the text, write the file again; the user
cancels the old card. Never call `send-chat`.

When sending is not available (the app has no Chat.ReadWrite consent, or
the Graph gate is on), the bot says so in place of the card. Offer an
email.
