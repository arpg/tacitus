- **A file's name never counts as your words when the assistant closes an
  item on your say-so.** With the web chat beside Slack, a file you drop
  into a web conversation with no words shows in Slack as its file name.
  The check of a close "on your word" read that name as something you
  typed, and a file can come from a sender. It now reads only the words
  you typed: none for a file alone, the caption for a file with one.
- **Cancel stops an Antigravity turn at once.** Before, a Cancel tap was
  accepted but `agy` kept working, and could stage drafts, until it ended
  by itself. A turn that runs past its time is now stopped the same way,
  so `agy` no longer keeps running after the bot gave up on it.
- **When Antigravity cannot run at all, Claude answers instead.** After
  Antigravity passed its network check, `agy` taken off the service
  account's PATH, or refused by `sudo`, gave a warning and no answer for
  up to a day. Claude now takes the turn with the usual fallback notice.
- **The reply check in a project room works on Antigravity.** The second
  pass failed before it started on an Antigravity turn, so the first reply
  was posted unchecked.
