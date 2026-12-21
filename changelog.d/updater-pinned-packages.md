- **An update that needs a new Python package installs it from the
  release's signed list.** A release now carries `requirements-pinned.txt`:
  each package an update may install, at one exact version, with the sha256
  of each file. When a release needs a package the install lacks, the
  updater installs it and the dependencies it needs on this computer from
  that list only, as the owner, into the new release's own folder, checks
  that each one imports, and only then switches; a file whose hash does not
  match, a network failure or a partial install leaves the running release
  as it was, and a failed health gate takes the packages back with the
  code. A failed install is tried again after one hour, then two, four and
  up to a day; one that fails the same way every time waits for a newer
  release. The update log, the doctor, `version` and the briefing name what
  was installed. A package the list does not cover waits for the one
  command, as before, and `"packages": "off"` in `~/.ea-private/update.json`
  turns installs off. System packages are never installed.
