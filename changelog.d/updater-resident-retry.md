- **The updater tries again to fill the assistant's packages.** When an update
  could not fill the assistant account's packages because the package index
  was away or the time ran out, a later run of the updater fills them into the
  installed release (after 1, 2, 4, 8, 16, then 24 hours), and the doctor and
  `update.py status` say when the next try is. A release is never held for it.
- **The assistant's packages come only from the updater's own Python build.**
  When the assistant's environment is not shown to be made from the same Python
  build as the updater's, the updater installs nothing for it and the doctor
  says the pip command installs the packages.
- **A Python reached through a link counts as the same build.** On Homebrew,
  Nix and alternatives-style installs the assistant's environment is made from
  a link to the interpreter; the updater now fills its packages there too.
