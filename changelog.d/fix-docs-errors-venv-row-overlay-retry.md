- **An install step that reads the assistant's settings tries twice.** On
  a new Mac account the first read can take longer than its limit, and the
  install stopped with advice that did not help. The step now reads once
  more, and when that gives nothing too, it says to run the same step
  again.
