- **A new Python requirement cannot reach a release without its pinned
  entry.** A test compares the requirement files with the pinned list for
  every name that is new or whose floor rose, and names the command that
  makes the missing entry, so an update can install each package a
  release adds.
