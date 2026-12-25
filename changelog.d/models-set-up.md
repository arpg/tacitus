- **Tacitus uses only the AI models that are set up on your computer.**
  With Claude alone or Codex alone, every task runs on that one and the
  other is never started. With both, your switch decides as before. If you
  picked Claude and it is no longer on the computer, chat goes on with
  Codex, and the rest waits and says what to change. Settings names the one model you have, and
  offers the choice when a second one is set up. The chat commands
  (`use codex`, `escalate`, `hand back`) pin only a model you have. A model that is out of
  quota or signed out for the moment still counts as set up.
- **When a model cannot finish, Tacitus says which one, why and what to
  do.** For example, it says that Codex hit a usage limit and that you can
  wait for it to reset. This covers chat, the scheduled runs, a
  conversation export and the plugins that Claude writes.
- **A Codex reply that had already started work is not done a second time
  by Claude.** If Codex made a draft or changed something and then stopped,
  the reply ends there and asks you to check the cards below it.
- **A plugin that needs Claude says so on a computer without Claude.** It
  does not start, and a line in its channel gives the reason at most once
  a week.
