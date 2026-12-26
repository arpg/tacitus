- **A read-only check shows whether your tasks still point at the right
  mail.** `thread_keys.py check` asks Outlook or Gmail, for each open task,
  where its message is now, and prints counts: same, moved, not found, or
  more than one message with that id. It changes nothing in the mailbox or
  the task list, asks about 200 tasks at most unless you say otherwise, and
  stops when the mail service does not answer. A switch from Mail on a Mac
  to a Microsoft sign-in will use the same look-up
  ([docs/macos-native-accounts.md](docs/macos-native-accounts.md), "The row
  key").
