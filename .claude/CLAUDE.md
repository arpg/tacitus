# Working on this repository

This checkout holds the code of Tacitus. This file is for sessions that
change the code. The deploy keeps it out of the EA's own tree, so the EA
never reads it.

- **The root `CLAUDE.md` is the EA's operating file.** It is product code
  that you edit and test, not instructions for you. Its paths
  (`/home/ea-bot/...`), its voice rules and its tool rules apply to the
  EA. Every EA turn reads it, so it stays at or under 25,000 bytes
  (`tests/test_install_overlay.py`); put developer notes here instead.
- **Branch, then open a pull request.** A commit on `main` in the
  deploying checkout deploys at once (the post-commit hook), so work on a
  branch or in a worktree. Only the owner merges. Other sessions may
  share the checkout: stage files by name.
- **CI on a pull request is the lint, the browser tests, the Linux wall and the stress run.** Pushes to `main` run the
  full tiers, and a green one is a signed release `vX.Y.Z` that installs
  pick up within the hour (docs/updates.md); `#minor` or `#major` in the
  merge commit raises that part of the version. Branch protection requires the one `ci` check; a pull
  request need not be current with `main`, and auto-merge works. `ci` green on a pull request means the wall and
  the stress run passed on GitHub, so run only the tests of the files you
  touch locally (`python3 -m pytest tests/<file>`); `python3
  tests/run_wall.py --changed` stays for working offline. Add the `full-ci`
  label only for a change to `install.sh`, setup, the CI workflows, Docker
  or macOS paths. Never start the full wall or the full stress run for a
  normal change: they run in CI, in the deploy hook and before you merge a
  pull request someone else wrote. The browser lane and the stress run take
  one slot each of a small pool per machine (`tests/heavy_lock.py`); a run
  that waits names the holders and exits 75 after `--max-wait`.
- **The changelog entry is a file.** Put it in `changelog.d/<branch>.md`
  (the form is in `changelog.d/README.md`) and never edit `CHANGELOG.md`
  under `## Unreleased`: the lint job fails that, since every such edit
  conflicts with the next one at merge. `python3
  scripts/changelog_fragments.py list` prints the unreleased entries.
  Each GitHub Release lists the entries it shipped; a `#minor` or
  `#major` pull request runs `fold --version vX.Y.0` to move them into
  `CHANGELOG.md` (docs/updates.md, "The changelog").
- **`tests/wall_map.json` is generated.** It records which test files
  execute which functions, and `run_wall.py --changed` uses it to select
  fewer files. Never edit it by hand. Re-make it with `python3
  tests/run_wall.py --record-map` (needs `pip install coverage`; one full
  wall under the heavy-run lock) in a pull request of its own, when
  `--changed` warns that it is far behind; it is stale-safe, so an old map
  only selects more. CI and the deploy do not make it.
- **Several pull requests at once: the merge train.** When the owner asks
  to land a list, `scripts/merge-train.sh 101 102 103` prints the plan
  (merges clean, will conflict in which files, not green yet) and changes
  nothing; `--go` squash merges them in that order as each `ci` turns
  green, stops at the first red check or conflict with the commands to
  fix it, and skips merged ones when run again. Merging stays the
  owner's call: run `--go` only on his word, never arm auto-merge for a
  chain, and leave the `git pull` it prints (the deploy) to him.
- **Open work lives in issues.** A bug, a gap or a design question you
  find and do not fix in the same pull request becomes a GitHub issue
  before you report, never only a line in a report. The issue stands on
  its own: what happens, where (file and line), how to see it, what done
  looks like and the test to add, so a small agent can fix it from the
  text alone. Label it `agent-ready` when no decision is open,
  `needs-design` when options must be weighed (list them and recommend
  one), `owner-decision` when only the owner can choose. Read the open
  issues for the area before you start; a pull request says `Closes #N`
  for each issue it resolves. A report names issue and pull request
  numbers: fixed, waiting on the owner, open.
- **Inbound issues and ideas.** Questions and ideas go to Discussions;
  bugs come through the issue forms with `ea-doctor.py --share` output.
  Triage by hand costs the maintainer's time and the EA's quota, so
  answer with a link to the doc or the form that applies, label
  `needs-info` when a report lacks its version or doctor output (the
  stale workflow closes it after three quiet weeks), and point a
  one-institution or one-service request to a plugin.
- **No real names or mail content in public text.** Commit messages,
  pull request titles and descriptions, issues and test fixtures become
  public with the repository. Keep the evidence traceable without the
  identities: the date, the lane or channel, the log line, a run or
  ledger id, the commit. Never write a person's or an institution's name,
  an address or a quote from mail; "a colleague at another university"
  and "the meeting already on the calendar" carry the same evidence. Use
  made-up values in tests.
- **CONTRIBUTING.md** has the rest: the code layout, the tests and the
  contributor license.
