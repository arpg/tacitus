- **On a Mac, a slow search in Mail no longer holds up the calendar.**
  Tacitus.app reads Mail on a thread of its own, one request after the
  other, and answers calendar, contact and status requests meanwhile. A Mail
  read now ends before the part of Tacitus that asked for it gives up, and a
  request that nobody waits for any more is not run. A Mail read with the
  permission not decided says so and shows no prompt. The app is a new
  version, so macOS can ask for its permissions once more.
