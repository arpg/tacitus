- **Changelog entries are files of their own, and a merge train lands
  several pull requests in order.** A change adds its entry as
  `changelog.d/<branch>.md` instead of a line under `## Unreleased`, so
  two pull requests merged the same day no longer conflict on
  `CHANGELOG.md`; CI fails a pull request that edits that section, and
  each GitHub Release lists the entries it shipped. `python3
  scripts/changelog_fragments.py list` prints the unreleased entries,
  and `fold --version vX.Y.Z` moves them into `CHANGELOG.md` when a
  version is named. `scripts/merge-train.sh 101 102 103` shows, for each
  pull request in order, whether it merges clean after the ones before
  it, which files would conflict, and whether its `ci` check is green;
  with `--go` it squash merges each one once its check is green, stops
  at the first that fails or conflicts with the commands to fix it, and
  skips the merged ones when run again.
