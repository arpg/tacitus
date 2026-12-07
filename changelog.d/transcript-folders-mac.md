- **On a Mac, a system folder named by its short path is refused as a
  transcript folder.** `/etc` and `/var` are links there; the check now
  matches a system folder as it is named and as it resolves.
