- **An install step that reads the assistant's settings tries twice.** On
  a new Mac account the first read can take longer than its limit, and the
  install stopped with advice that did not help. The step now reads once
  more, and when that gives nothing too, it says to run the same step
  again.
- **The doctor checks the assistant's packages when it has no Python
  environment of its own.** Its tool calls then run the system Python,
  which no update touches. The `ea-bot: packages` row now asks that Python
  which required packages it holds, and names the ones it lacks or holds
  in too old a version, and the step that adds them. On a Mac, where this
  is the normal state, it names the command for the Python the chat uses,
  or, when the packages do not install on that Python, the step that gives
  the assistant an environment of its own.
  Before, there was no row.
- **The request page for your IT group no longer names a model or an
  account for you.** `docs/it-request.md` said which hosted model reads
  the mail and whose subscription pays for it. That is now a field you
  fill in. The architecture page names the per-thread session as the
  default lane, and the install testing page lists the jobs a pull request
  runs.
