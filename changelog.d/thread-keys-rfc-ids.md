- **Tacitus now keeps each mail item's own mail ids beside it, so an item can keep its thread when the mail service behind it changes later.** For
  each new item made from a message, on Outlook and on a Gmail install,
  it records what the service said of the message (the mailbox, the
  service's ids) and the Message-ID and References the sender wrote.
  Nothing uses the record to close or join anything yet.
  `thread_keys.py compare` prints, in counts only, how a join on those ids
  would differ from today's; `thread_keys.py backfill --limit 50` records
  older items when you run it, and no update runs it for you.
