- **An update that needs a new Python package waits and says the one
  command to run.** Before it installs a release, the hourly updater
  checks the release's package lists against its Python. A package that
  is missing, or older than the release asks, holds the release; the
  doctor, the status light, `version` and the morning briefing name the
  package and the command. Once the command has run, the next hourly run
  installs the release. The updater still installs no package itself.
