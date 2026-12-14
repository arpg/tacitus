- **An Antigravity turn starts only when its sandbox is shown to have no
  network.** A Codex turn's commands cannot reach the internet, and Codex
  says so itself; the Antigravity CLI says nothing. Its readiness check
  now runs one command inside its sandbox that tries the internet, and
  the same command outside it. With a pass (kept a day) chat and
  scheduling run on Antigravity as before; otherwise Claude takes the
  turn and Models shows Antigravity as not set up. An install that never
  picks Antigravity is not affected.
