- **An install step that reads the assistant's settings tries twice.** On
  a new Mac account the first read can take longer than its limit, and the
  install stopped with advice that did not help. The step now reads once
  more, and when that gives nothing too, it says to run the same step
  again.
- **The doctor checks the assistant's packages when it has no Python
  environment of its own.** Its tool calls then run the system Python,
  which no update touches. The `ea-bot: packages` row now asks that Python
  which required packages it holds, and names the ones it lacks and the
  install step that adds them. Before, there was no row.
