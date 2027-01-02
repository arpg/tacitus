- **Scheduled runs renew the Outlook sign-in again when your app uses a
  client secret.** With the mail service on, the run dropped the secret
  for every step, so the briefing's own read of the mailbox failed with
  "Graph token expired" and the briefing used old data. The steps that run
  as you get it back; the assistant's own runs still never do.
