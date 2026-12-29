# Updates

An install keeps itself current the same way Claude Code does. A small
job checks for a new release every hour. The job installs the release
when nothing is running. The user sees one line about the update in the
next morning briefing. There is no update button. There is no rollback
command to learn. A release that does not come up healthy is reverted by
the same job. The job holds back the version it refused until a newer
version appears.

This page is the design reference and the operator's reference. The
pieces:

| Piece | Where |
|---|---|
| The release channel: a signed tag `vX.Y.Z` on every green push to `main` | `.github/workflows/ci.yml`, job `release` |
| The release notes: a GitHub Release per tag, and what an install records of it | `scripts/release_notes.py` |
| The changelog: one file per change, folded in when a version is named | `changelog.d/`, `scripts/changelog_fragments.py` |
| The trust root: the public half of the signing key, pinned on each install | `.release-key.pub`, then `release_key` in `~/.ea-private/update.json` |
| The `stable` channel: a tag the maintainer moves | `scripts/cut-tag.sh --stable` |
| The updater on an install | `scripts/update.py` |
| The Python packages a release may install: its signed pinned list, the install, the path | `requirements-pinned.txt`, `scripts/pinned_packages.py`, `preprocessor/release_packages.py` |
| The release layout under `/opt` (made once, as root) | `deploy/harden-permissions.sh`, `deploy/macos/install-services.sh` |
| The timer | `tacitus-update.timer` (Linux), `<prefix>.tacitus-update` LaunchDaemon (macOS) |
| What the user sees | the doctor's `updates` row, one briefing line, the `version` chat command |
| The relay host | `relay/tacitus-relay-update.timer`, `scripts/update.py relay` |

## The channel

### Release tags

Every push to `main` runs the full CI tiers. When they pass, the `release`
job creates an annotated tag on that commit and pushes it. The job runs
after the `ci` summary job, and only on pushes to `main`.

- The version is the newest `vX.Y.Z` tag in `main`'s history with the
  patch number raised by one. A `#minor` or `#major` marker in the
  released commit (the merge or squash commit) or in the body of the pull
  request it merged raises that part instead and resets the parts below
  it. A footer line `release: minor` (or `major`) in the pull request
  body also raises that part. A marker must be a whole token between
  spaces or line ends. `#minor,` or a quoted `` `#major` `` raises
  nothing. The job never reads older commits, so a message that only
  mentions a marker cannot raise a later release. Put the marker in the
  pull request's title or body.
- A commit that a newer release already contains gets no tag. Two pushes
  in quick succession can finish out of order, and the older one must
  never get the higher number. The job runs in a concurrency group of its
  own, so two releases never compute the same number.
- The job signs the tag with an SSH key held as the secret
  `RELEASE_SIGNING_KEY` of the `release` environment. It runs
  `git -c gpg.format=ssh -c user.signingkey=<file> tag -s` in the one
  step that sees the secret ("Supply chain", below). Before it pushes,
  the job checks that the secret's public half is the committed
  `.release-key.pub` and verifies its own tag with it.
- A lightweight tag `channels/latest` moves to the same commit. It is a
  pointer for people and dashboards. The updater does not trust it.
- With no secret set, the job prints a warning and tags nothing. A fork
  or a repository before the one-time setup stays green.
- Once the tag is pushed, the job creates a GitHub Release for it. The
  release body is the release notes (below). The job runs
  `gh release create --verify-tag --notes-file`. A Release that cannot be
  made is a warning and the job stays green. The signed tag is the
  release, and the notes describe it.

A tag pushed with the workflow's own token does not trigger any
workflow. A release tag therefore does not run CI a second time. The
commit it names has already passed the tiers. The macOS tiers that run
on tags run only when the maintainer pushes a tag by hand or uses Run
workflow.

A hand-cut tag (`scripts/cut-tag.sh vX.Y.Z`) is not signed, and installs
skip it. To move the minor or major number, put the marker in the merge
commit instead.

### Release notes

`scripts/release_notes.py` writes the release notes from the commit
history between the previous release and the new tag. It lists the
entries in merge order:

- **What changed**, when there is any: the changelog entries of the files
  in `changelog.d/` that the range added (`changelog.d/README.md`). Each
  entry appears as it stands at the tag, with its pull request. A file
  that does not parse is left out with a warning. The updater reads none
  of it.
- **Changes**: one line per first-parent commit. A merge commit gives the
  pull request's title (the line after `Merge pull request #N from ...`).
  A squash commit gives its subject without the trailing `(#N)`. A direct
  commit gives its subject. A title states the mechanism in one line
  (CONTRIBUTING.md), so the line is the change. Each line links its pull
  request and names the commit.
- **Owner steps**, when there are any: each line that starts with
  `Owner-steps:` in a commit message of the range (the merge or squash
  commit and the commits a merge brings in) or in the message of the
  annotated tag. Never a pull request body or a Release body: those can
  change after the merge, and the briefing hands each step to the owner
  as an instruction. The line names one step. With nothing after the
  colon, the list items under it are the steps. Fenced code is skipped,
  and `none` is no step.

The previous release is the newest `vX.Y.Z` tag in the new tag's history
below it. If there is no such tag, the new tag is the first release and
every commit in its history is a change.

```
python3 scripts/release_notes.py v1.2.2..v1.2.3          # Markdown, the Release body
python3 scripts/release_notes.py --tag v1.2.3 --json     # {"tag", "previous", "changes": [{"subject", "pr", "sha"}], "owner_steps": [...], "entries": [...]}
python3 scripts/release_notes.py --tag HEAD              # what the next release would say
```

### The changelog

Each change gets its own file, `changelog.d/<branch>.md`. It is never a
line under `## Unreleased` in `CHANGELOG.md`. When nine pull requests each
add a line at the top of that section, they conflict at every squash merge
after the first. The lint job fails a pull request that adds or changes an
entry there. Run `scripts/changelog_fragments.py lint` to check. A branch
whose merge base predates `changelog.d/` is not held to this rule.

Where the entries are written down:

- **Every release**, by CI with no manual step: the GitHub Release of each
  tag lists the entries its range added ("What changed", above). The fold
  into `CHANGELOG.md` cannot happen there. A commit reaches `main` only
  through a pull request with a green `ci` check, and this rule binds
  admins too, so the release job cannot push one. A commit made after the
  tag would not be in the release it describes.
- **On `main`**, `## Unreleased` holds one line that says the entries are
  in `changelog.d/` and that `python3 scripts/changelog_fragments.py list`
  prints them, newest first. This stays true with no manual step.
- **A named version** (`#minor` or `#major`): the pull request that
  carries the marker runs
  `python3 scripts/changelog_fragments.py fold --version vX.Y.0`. This
  moves every entry (the files, and the entries `## Unreleased` held from
  before `changelog.d/`) under `## vX.Y.0 (date)`, newest first, and
  removes the files. It refuses a version that is already tagged, and a
  second run changes nothing. `cut-tag.sh` points at it when a version has
  no heading.

An install records the notes when an update comes up healthy (step 13).
The list of changes is the body of the tag's GitHub Release, read with
the API, when that release starts at the version installed before.
Otherwise, when the API does not answer or the install skipped a release,
the list is made again from the history in the updater's cache since the
version installed before. The owner steps always come from that history,
the commit messages between the installed version and the verified tag,
and the tag's own message. The Release body is shown, never trusted. The
status file keeps them under `notes` (`tag`, `previous`, `notes_url`,
`count`, `changes`, `owner_steps`, `source`), and the notes of the ten
releases installed before under `notes_history`.

### The trust root

`.release-key.pub` holds one or more `ssh-ed25519` public keys, one per
line. Each install pins these keys outside every release tree. The pin is
the `release_key` setting in the owner-private
`~/.ea-private/update.json`. It holds a list of key lines, or the
absolute path of a key file. The owner or root must own that file, and no
one else can write to it. The root step (`update.py layout`) writes the
pin once, from the first installed release's `.release-key.pub`. An
install made before the pin exists writes it on its next run, from the
release it runs then. After that, no release changes the pin. `apply`
never rewrites it. The updater builds an allowed-signers file from the
pin. It uses the principal `tacitus-release` and the namespace `git`. The
updater accepts a tag only when all of these hold:

1. It is an annotated tag, and the name inside the tag object is the name
   of the ref. A ref `v9.9.9` that points at the signed object of
   `v0.1.3` is refused, so an old release cannot pose as a new one.
2. It carries an SSH signature (`-----BEGIN SSH SIGNATURE-----`). A PGP
   block is refused before git sees it.
3. `git -c gpg.ssh.allowedSignersFile=<file> verify-tag` exits 0 and says
   `Good "git" signature for tacitus-release with ED25519 key`.
4. The commit it names is in the history of the repository's `main`,
   fetched beside the tags
   (`git merge-base --is-ancestor <commit> origin/main`).
5. The release's own `.release-key.pub` names no key the pin lacks.

A key rotation is a release signed by the old key whose
`.release-key.pub` names the new one. Installs refuse it (condition 5)
and log it. The doctor's `updates` row warns about it. This continues
until the owner checks the new key against the maintainer's announcement
and adds its line to `release_key`. The install stays on the newest
release the pin covers. A release that only drops a key installs. The
pin keeps trusting the dropped key until the owner removes its line. A
key that leaks is replaced the same way: the owner removes the leaked
line.

### Channels

| Channel | Follows | Default for |
|---|---|---|
| `latest` | the newest signed `vX.Y.Z` tag | the `assistant` and `collaborator` modes |
| `stable` | the signed `vX.Y.Z` tag at the commit `channels/stable` points to | the `reviewer` mode |
| `off` | nothing; the install stays where it is | |

`channels/stable` is an annotated tag. The maintainer moves it with
`scripts/cut-tag.sh --stable [vX.Y.Z] [--push]`. The script runs the
release tests (docs/EVAL.md, "Release tests") on HEAD. HEAD must be the
release being tagged. The script moves the pointer only on a green or
amber verdict. The pointer itself is not signed. It can only choose among
signed releases. The updater never moves an install backwards (below).

The channel is the `channel` field in the owner-private
`~/.ea-private/update.json` (0600, owned by the owner). Valid values are
`auto` (the mode's default), `latest`, `stable` and `off`. For example:
`{"channel": "off"}`. Only that file can turn updates off or pin a channel.
The `update.channel` field in `~/.ea/config/ea-config.json` (the template
carries `auto`) is in the EA user's space. Any value there reads as `auto`.
The EA can neither stop updates nor choose its channel. The doctor's
`updates` row warns when ea-config.json names `latest`, `stable` or `off`
and update.json names none. The warning reads: "channel set in ea-bot
space; move it to update.json". The root step reads the same rule
(`update.py channel`). The repository the updater reads is fixed in the
code (`https://github.com/arpg/tacitus.git`). Only the owner-private file
can change it (`"repo": "<url>"`). ea-config.json can never change it.

## The updater

`scripts/update.py` uses the standard library and git. It also uses
pip for one step: installing a package that a release needs, taken
from the release's signed pinned list ("New packages"). The script
runs as the owner. It never runs as root. It never runs as the EA
user.

```
python3 /opt/ea-system/scripts/update.py status            # what is installed, what the channel offers
python3 /opt/ea-system/scripts/update.py check             # fetch tags, verify, say whether an update is due
python3 /opt/ea-system/scripts/update.py apply --dry-run   # everything up to the swap, in a scratch directory
python3 /opt/ea-system/scripts/update.py apply [--tag vX.Y.Z]
python3 /opt/ea-system/scripts/update.py run               # what the timer runs: apply on the channel, quiet when current
python3 /opt/ea-system/scripts/update.py verify            # the health gate, on what runs now
python3 /opt/ea-system/scripts/update.py rollback          # back to the previous release by hand; holds the current one back
```

### The release layout

```
/opt/ea-system                  -> ea-system.releases/current     (root's link, made once)
/opt/ea-system.releases/        owner:ea 0750
    current -> v0.1.7           the owner's link, switched with rename()
    previous -> v0.1.6
    v0.1.6/  v0.1.7/            each a `git archive` of a verified tag, with .version and .deployed-commit
        .packages/              only when the release needed a package: what the updater installed
        .packages.json          from the release's pinned list, and the record of it ("New packages")
```

The `/opt` directory belongs to root. The owner cannot create anything
beside `/opt/ea-system`. A root step creates the release directory once
and replaces the code tree with a root-owned link. On Linux, this step is
`deploy/harden-permissions.sh`. On macOS, this step is
`deploy/macos/install-services.sh`. Both run through
`scripts/update.py layout`. After this step, every switch happens inside
the owner's release directory. A new link named `.current.new` is renamed
over `current`. This rename is atomic. A running process keeps the files
it started from. The release it came from stays on disk as `previous`.

The root step converts a tree only when an update channel is active. This applies to a new install
where `/opt/ea-system` does not exist yet and the template is `auto`. It also applies to an existing
install whose private `update.json` names `latest`, `stable`, or `auto`. It applies to an existing
install whose `ea-config.json` has any `update.channel` setting, which reads as `auto`. A tree that
the post-commit hook writes stays a plain directory if its config has no `update` key and
`update.json` has no channel. The updater leaves this plain directory alone. The updater also leaves
the tree alone if `update.json` says `off`. This describes the maintainer's machine. Commits on
`main` in the checkout deploy through the hook. Nothing updates them from GitHub behind it. Once the
layout exists, the hook leaves `/opt` and the EA user's copy alone. It prints "deploy skipped:
managed by the updater".

### One update, step by step

```mermaid
flowchart TB
    timer["The hourly timer, as the owner"] --> fetch["Fetch the tags into an owner-private cache"]
    fetch --> pick["Pick the channel's newest release,<br/>newer than the installed one, not held back"]
    pick --> verify{"Signed with the pinned key,<br/>on main's history?"}
    verify -->|no| older["Skip it; try the next older one"]
    verify -->|yes| pkgs{"Every package it needs installed,<br/>or on its signed pinned list?"}
    pkgs -->|"not on the list"| hold["Hold the release;<br/>the briefing names the one command"]
    pkgs -->|yes| stage["Stage the code; install missing packages<br/>from the pinned list, hashes checked"]
    stage --> smoke{"Config valid and<br/>every entry point compiles?"}
    smoke -->|no| holdv["Delete the stage, hold the version back"]
    smoke -->|yes| idle["Wait until nothing runs, up to ten minutes"]
    idle --> swap["Move ea-bot's copy, swap current and previous,<br/>restart the bot and the mediator"]
    swap --> gate{"Health gate, 60 seconds"}
    gate -->|pass| record["Record it; one line in the next briefing"]
    gate -->|fail| rollback["Roll back: the old release and its packages,<br/>restart again, hold the version back"]
```

*Figure 1. One update, from the hourly timer to the next briefing. The
updater runs as the owner. It installs only a release whose tag is
signed with the pinned key and sits on `main`'s history, and only the
Python packages that release's signed pinned list names, with their
hashes checked, into the release's own folder. A release that fails its
smoke test is never switched to; one that fails the health gate is
switched back, with its packages, and held back until a newer release
appears.*

1. **Lock.** One updater at a time (`~/.ea-private/update/update.lock`).
2. **Fetch.** The tags (`v*` and `channels/*`) go into an owner-private
   bare cache, `~/.ea-private/update/tacitus.git`.
3. **Pick.** The channel's newest signed release. It must be newer than
   the installed one (a lower or equal version is never installed), and
   not the version held back after a failed gate.
4. **Verify** the tag as above, against the pinned `release_key`: the
   signature, the commit in `main`'s history, and a key list the pin
   covers. A tag that fails is skipped and the next older one is tried.
   Then the **packages**: the release's requirement lists, read from the
   verified cache, against the interpreter the updater runs on ("New
   packages", below). A package missing that the release's pinned list
   does not cover (or with installs off) holds the release before
   anything is staged.
5. **Stage.** `git archive` of the tag's commit into
   `/opt/ea-system.releases/.staging-<tag>`, with `.version` (the tag) and
   `.deployed-commit` (the short commit) beside the code. When a package
   is missing, the pinned install into the stage's own `.packages`
   follows; a failure removes the stage and holds the release.
6. **Smoke.** `python3 tests/validate_config.py --ci` in the staged tree,
   and every entry point compiles: `ea-chat-bot.py`, `run-agent.sh`
   (`bash -n`), `scripts/update.py`, `scripts/ea-doctor.py`,
   `preprocessor/*.py` and the bot's parts, `preprocessor/chatbot/*.py`. A failure deletes the stage and holds the version
   back.
7. **Wait for idle.** No bot dispatch in flight (`~/.ea-private/bot-inflight.json`,
   the lanes other than `resident` and `deferred`, the rule the deploy
   hook uses) and no `run-agent.sh` or `run-plugin.sh` of the owner
   running. Up to ten minutes; still busy, the stage is deleted and the
   next timer run tries again.
8. **The EA user's copy.** `scripts/deploy.sh --from <cache> --ref
   refs/tags/<tag>` moves `<ea-bot home>/ea-system` to the same commit,
   with the deploy hook's checks on that tree.
9. **Swap.** `current` now names the new release; `previous` the old one.
10. **Restart** the bot, through the sudoers grant the deploy hook uses
    (`sudo -n systemctl restart ea-chat-bot.service`, or `launchctl
    kickstart -k` on macOS), and the mail mediator (a signal; its unit
    restarts it). Every update restarts both, unlike the hook, which
    restarts only for code held in memory: each service resolves its own
    path when it starts, so it keeps reading the release it started from,
    skills and `CLAUDE.md` included, until it restarts. The release before
    stays on disk as `previous` for the same reason. The idle wait in
    step 7 is what makes the restart free.
11. **Health gate, 60 seconds.** The service is active with the same main
    process throughout, its log (`~/.ea-private/logs/chat-bot.log`, or `slack-bot.log` on an install that has it, and
    the journal or the launchd log) shows the chat frontend connected and,
    when the instance before it served the web chat, `web chat serving
    on`, and no `Traceback` and no `refused to start`. The mediator passes
    on its process alone (and its journal on Linux). With no log to read,
    a process that stays up 20 seconds passes. On an install with no
    service to restart the gate is the smoke alone.
    When the gate passes, the updater also restarts the owner's user
    units `ea-tool-gateway` and `ea-dashboard`, each only when it is
    loaded and active (`systemctl --user`, with `XDG_RUNTIME_DIR` set when
    unset). Both run `preprocessor/` from the live tree. An absent or
    stopped unit is left alone, and a failed restart is one warning line
    in the update's status, never a rollback. On a Mac the gateway, where
    one runs, restarts the same way (`deploy/macos/tool-gateway.sh
    --restart`); a Mac has no dashboard.
12. **Rollback**, when the gate fails: `current` goes back to the old
    release (with its own packages folder, untouched), the EA user's copy
    back to its old commit, the services restart again, and the version
    is recorded as held back. It stays held back until a newer release
    appears or `apply --tag` names it.
13. **Record.** `~/.ea-private/update/status.json` (the owner's copy) and
    `~/.ea/state/update-status.json` (the copy the EA reads, written as
    the EA user), with the new release's notes ("Release notes", above).
    Releases older than `previous` are deleted, except the three newest.

### The Mac app

On a Mac whose owner has the helper Tacitus.app
([macos-native-accounts.md](macos-native-accounts.md), "The app on a
Mac"), each run of the timer ends with `scripts/native_app.py ensure` from
the installed release: after an update that passed its health gate, and
also when there was nothing to update. The release names one build of the
app by its hashes; when the app on disk is another one, the step fetches
the named one, checks it and exchanges the two. A rollback brings back the
older release's app the same way, within the hour. The step never fails an
update and never holds a release back: its error is in
`native_app.py status` and in the doctor. On a Mac without the app, and on
Linux, it does nothing.

### Codex

Claude Code updates itself. Codex does not: `ea-bot` runs a copy of your
own Codex, in a folder of its own (`~ea-bot/.local/codex-vendor`), which
`deploy/enable-codex.sh` made. Where Codex is set up, each run of the
timer keeps that copy as new as the Codex in your own account
(`enable-codex.sh --refresh`, from the installed release). It needs no
root and asks nothing. When your Codex is newer, and only while no chat
and no scheduled work runs:

1. It copies your Codex beside the one in use.
2. It proves the copy as `ea-bot`: the program starts, reads the sign-in,
   knows the options of a turn, and keeps a command in its sandbox. No
   model is called.
3. It puts the copy in place in one step and keeps the old one in
   `codex-vendor.old`.
4. When the copy then fails to start a run, the next run of the timer
   puts the old one back.

`ea-bot`'s settings (the model, the effort) and sign-in are not touched. A
copy that fails its proof is not put in, and a version that was refused or
put back is not tried again until the next Tacitus release. The step never
fails an update. `update.py status` names the copy (`Codex:`) and why it
is not the newest. The doctor's row `ea-bot: Codex program` is then a
warning with the one command to run by hand: `bash
deploy/enable-codex.sh`. It is a warning too when updates are off and your
own Codex is newer.

The copy is as new as your own Codex, so update that one as you installed
it (`npm install -g @openai/codex@latest`, `brew upgrade --cask codex`).

### New packages

Before it stages a release, the updater reads the release's
`requirements.txt` from the verified cache. It also reads
`requirements-slack.txt` when the owner-private `chat.json` names Slack.
It checks each line against the interpreter it runs on. The timer runs
it on the services' interpreter, on Linux and macOS. A package that is
not installed, or that is older than the line's `>=` floor, is missing.
A line that ends in `# optional` (pypdf, which the code can do without)
is never missing. Only owner-side facts decide what is checked. Nothing
in the EA user's space can hold an update.

**The pinned list.** A missing package installs only from the release's
own `requirements-pinned.txt`. This file is part of the signed release.
The tag's signature covers the commit. The updater reads the file from
that verified commit in its owner-private cache
(`git show <commit>:...`), after every check in "The trust root". It
never reads the file from a tree on disk. Each entry pins one exact
version and the sha256 of every file that version may come as, in pip's
`--require-hashes` form:

```
made-up-client==1.2.3 \
    --hash=sha256:<64 hex digits> \
    --hash=sha256:<64 hex digits>
made-up-helper==0.4.0 ; sys_platform == "darwin" --hash=sha256:<64 hex digits>
```

Nothing else is read (`scripts/pinned_packages.py parse`). A URL, a path,
a VCS reference, an extra, a range, an option such as `--index-url`, an
include (`-r`), or a comment on an entry's line refuses the whole list. A
marker after `;` may compare `sys_platform`, `platform_machine`,
`platform_system`, `os_name`, `implementation_name`, `python_version` or
`python_full_version` with a quoted value, joined by `and` or `or`.

**What installs.** Every missing package must have an entry that applies
on this machine at or above its floor, or nothing installs. The updater
installs what this machine needs and nothing else. It runs as the owner,
never as root (a run as root installs nothing). It uses the interpreter
the check used. It installs into the new release's own folder,
`<stage>/.packages`, before anything switches:

1. Run `pip download --no-deps --require-hashes --only-binary=:all:` for
   the missing packages' entries, from the index named on the command
   line, into a fresh owner-private folder. pip reads no configuration
   file and no `PIP_*` or `PYTHON*` variable (`--isolated`,
   `PIP_CONFIG_FILE` set to the null device, `python3 -I`). Its download
   cache is the updater's own, `~/.ea-private/update/pip-cache`.
2. The updater then checks each file. It must be a wheel of one entry, at
   its version, whose sha256 the entry names. Its `.dist-info` folder and
   METADATA must name that entry. The tags in its file name must match
   the tags its WHEEL file gives, so a wheel renamed for another platform
   is refused. There must be one file per entry and no other.
3. The updater reads the dependencies each wheel declares (its
   `Requires-Dist` lines, with this machine's markers and no extras). If
   the interpreter lacks a dependency, or holds it outside the declared
   range, the updater needs an entry in that range and steps 1 and 2
   fetch it. A dependency the list does not hold stops the install. An
   entry nothing needs on this machine is never fetched, so an entry with
   no wheel for this machine stops only an install that needs it.
4. Run `pip install --no-index --no-deps --target <stage>/.packages` of
   the checked files, offline. A wheel runs no code as it installs, and
   there is no dependency resolution. Nothing outside the list is ever
   fetched.
5. The updater then checks the folder. The distributions must be exactly
   those entries at their versions. Each file their `RECORD` names must
   be there with its hash, and no other file is, bytecode included. No
   one but the owner can write what went in. A wheel whose regular
   package (an `__init__.py` at the top) would hide a package another
   installed distribution provides is refused. For example,
   `google/__init__.py` first on the path would hide every `google.*`
   package of the interpreter. A namespace portion of its own (no
   `__init__.py`) merges and passes.
6. The updater writes the record, `<stage>/.packages.json`. It records
   what went in and the interpreter it suits (its cache tag, platform,
   machine and environment, `sys.prefix` as Python spells it: `/usr`, a
   venv's folder, or Homebrew's `opt` link, which a patch upgrade of the
   same Python keeps).
7. The updater runs the import check. A child of the same interpreter,
   with the stage's folder taken through the hook, imports each installed
   package and each import the release's code (`ea-chat-bot.py`,
   `preprocessor/`, `botcore/`, `scripts/`) makes of them, except one in
   a `try` that runs without it. A failure holds the release.

The release is then smoked, swapped and gated as any other. A failed
download, a hash that does not match, a network failure, a failed or
partial install, or any check above removes the stage. The running
release, its packages included, is left as it was, and the new one is
held as below. A failed health gate switches back to the release before,
whose own folder is untouched, so the rollback takes the packages back
with the code. Older releases go with their folders.

**Trying again.** The hold stores a key made from the release's commit,
the packages the check names, and the interpreter. A failure that the
same release always produces on this interpreter (a hash mismatch, a
file not on the list, a missing dependency, a renamed wheel, a package
that would shadow another) is not retried until the key changes. The key
changes when there is a newer release, when the owner installs a package
by hand, or when a different interpreter is used. Any other failure (a
network error, a pip error, an import check failure) is retried after 1,
2, 4, 8, 16 attempts, then every 24 hours, with no export or download
between retries. `update.py apply --tag vX.Y.Z` retries immediately. The
status file stores a fixed reason code (`download`, `hash`,
`not-listed`, `tags`, `hidden`, `import`, ...) and pip's output filtered
to letters, digits, and plain punctuation only. The EA reads its own
copy of the status. An index's error text is not treated as an
instruction. The update log stores the full output.

**How the code finds them.** `preprocessor/release_packages.py` adds
`<release>/.packages` to `sys.path`, before the interpreter's own
site-packages. This happens in a process that runs that release's code.
It only applies when the folder and its record are owned by the owner
(or root), no one else can write to them, and the record names that
process's interpreter and environment. Otherwise, the hook changes
nothing. A process running in a different environment, such as a cron
job on the system Python while the services run in a venv, does not pick
up the folder. The updater checked and installed packages for the
services' environment only. The doctor, when run on such a Python,
reports the packages it is missing and gives the one command to install
them. Each process picks up the folder of the release it started from
(the hook's real path), so packages move with the code at the next
start. Every module that imports a package from outside the standard
library, a string that names one (`importlib.import_module("pypdf")`),
or a botcore module that does, must import the hook first. It can do
this directly, through a module that already imports the hook, or
through its package's `__init__.py` (tests/test_release_packages.py
enforces this). The doctor imports the hook before any row, so
`slack: packages` reflects what the services see. The updater itself
never imports the hook, so its check reads the interpreter's own
packages.

**The settings.** Both settings are in the owner-private `update.json`,
which is the only place that counts. Nothing in the EA user's space, no
mail, and no chat text can add to the list, start an install, or turn
installs on:

- `"packages": "install"` (the default) or `"off"`. With `off`, or any
  other value, a release that needs a package waits for the owner's
  command, as described below, and pip never runs.
- `"package_index": "<url>"`: the index pip downloads from. It must be
  `https://` or a `file:///` folder for a local mirror. PyPI is used
  when this is unset. The hashes decide what installs, never the
  index.

**When nothing installs**, because the list does not cover a package,
the release has no list, the list is refused, installs are off, or the
install failed, the release is held. See "Trying again" above for
retry behavior on a failed install. The hold names each package, the
reason the list did not install it, and one command: the pip line that
`scripts/install/setup.sh` runs. This uses that interpreter's own pip,
with `--break-system-packages` only when the Python is externally
managed (Debian, Ubuntu, Homebrew). For example:

```
/usr/bin/python3 -m pip install --break-system-packages --no-warn-script-location 'made-up-client>=1.2'
```

The doctor's `updates` row, the status light ("An update needs a
package"), `version` and the morning briefing (`Owner step: run ...`)
show that a package install is needed. The check runs again on every
hourly run. Once the command has run, the next run installs the release.
Unlike a failed health gate, it does not wait for a newer release. On
macOS the command writes into Homebrew's Python, where `brew upgrade`
can replace the packages. The next release's check then names them
again.

**What the owner sees** of an install: the update log names each package
as it installs (`journalctl -u tacitus-update`, macOS
`~/.ea-private/logs/update.log`). The status file keeps them
(`packages`, and `last_apply.packages`). The doctor's `updates` row,
`version`, `update.py status` and the briefing line after the update
("It installed Python packages from the release's signed list: ...")
name them.

**System packages** (apt, dnf, Homebrew) are never installed by the
updater. Their managers need root or change a prefix every program on
the machine shares. They resolve their own dependencies and run their
own scripts. None can be pinned to a hash in the release the way a wheel
is. The list takes Python packages only. A release that needs a system
package says so in an `Owner-steps:` line ("Release notes"), which the
briefing hands to the owner.

**For the maintainer.** A pull request that adds a line to
`requirements.txt` (or `requirements-slack.txt`), or raises a floor,
adds the package's entry to `requirements-pinned.txt`, and an entry for
each dependency an install may lack.
`python3 scripts/pinned_packages.py line NAME==VERSION` prints the entry
with the sha256 of every wheel PyPI holds for that version, and the
dependencies that version declares on standard error.
`python3 scripts/pinned_packages.py check` parses the list.

A test holds the rule. `python3 scripts/pinned_packages.py lint` reads
both requirement files, `requirements-pinned-baseline.txt` (the floors
that existed when the lint began, which need no entry) and the list. For
each name the baseline lacks, or whose floor is above the baseline's, it
needs an entry at or above that floor, and it exits 1 naming the
`line` command that makes it. A line that ends in `# optional` is not
read. The test in `tests/test_update_packages.py` runs it, so a pull
request that adds or raises a requirement without its entry fails the
wall. Leave the baseline as it is.

**The assistant's copy.** The assistant's account runs its tool calls
from its own copy of the code (`<its home>/ea-system`) on its own
environment (`<its home>/ea-system/.venv`), so `.packages`, which is for
the services' environment, is not for it. After the owner's part of a
release is staged, the updater does the same for that environment, into
a second folder of the same release:

```
/opt/ea-system.releases/vX.Y.Z/
    .packages.resident/         what the assistant's environment lacks, from the same pinned list
    .packages.resident.json     the record: that environment, the release, its commit
```

- **What it lacks** is read as data, never by running that Python or
  its pip (the environment is in the assistant's home, where its account
  writes): the one `lib/python3.N` folder, the names of the
  `<name>-<version>.dist-info` folders in its `site-packages`, and the
  first field of their `RECORD` lines (which top-level name each
  provides), each opened with no link followed
  (`preprocessor/resident_packages.py`). A package absent or below its
  floor counts, as in the owner's check.
- **The install** is steps 1 to 6 above, as the owner, on the updater's
  interpreter, from the same list with the same checks of each file and
  of the folder, with the assistant's environment in place of the
  interpreter's (what it holds, what would be hidden). So it runs only
  when that environment has the updater's Python version and its
  `pyvenv.cfg` names the interpreter the updater's own Python was made
  from; another version, or a build the two cannot be shown to share,
  gets no folder and the pip command the doctor names installs the
  package. There is no import check: that would run the
  assistant's interpreter.
- **It never holds a release.** What the assistant's space says cannot
  stop an update: a list that does not cover a package, another Python
  version, a refused wheel or a failed download leaves no folder, the
  release installs, and the reason is kept in the status file
  (`resident_packages`). A false listing changes only what verified
  files of the list go into the assistant's own folder. With no list, or
  an empty one, nothing is said at all.
- **A failed fill is tried again.** The assistant's side never holds the
  release, so a failed fill leaves the release installed without the
  folder. After a failure that another try could pass (the index was
  unreachable, the time budget ran out), the status entry keeps
  `"final": false`, `attempts` and `retry_at` (the owner's own backoff,
  1, 2, 4, 8, 16, then 24 hours). A later run of the updater with the
  release already installed builds the folder and its record in
  `.staging-resident-<tag>` beside the release, which the owner holds,
  with the same plan and checks, and moves them into the installed
  release only when whole: the folder first, the record last. A try that
  fails leaves the release as it was and sets the next `retry_at`. A
  failure the same release always gives (`"final": true`) is not tried
  again, and neither is a state no try can pass (packages off, another
  Python version or build): that entry has no `retry_at`. A run that
  installs nothing, also one that finds a newer release held for
  packages or deferred, makes the try. A folder with no record, left by
  a run that was killed between the two moves, goes before the try. The
  doctor's row and `update.py status` say when the next try is.
- **Who takes it.** The hook takes `.packages.resident` only in a
  process whose copy of the code another account (the owner) holds and
  that process's account cannot write: the installed release, every
  folder above it, the folder and its record must be the owner's or
  root's alone; the record must name that process's Python version,
  platform, machine and environment (the venv's folder, links
  resolved); and the record's commit must be the commit the copy is at
  (`.git/HEAD`), so code and packages are of one release. The owner's
  processes and root never look at it, and no process ever takes a
  folder its own account could write. A rollback takes the folder back
  with the code: the release before has its own, or none.
- **The lanes.** The chat lanes lead their PATH with the assistant's
  venv when it holds every package of `requirements.txt`; a package the
  installed release holds for it in this folder counts as held when the
  assistant's copy of the code is at that release's commit, the hook's
  own rule. At another commit (a copy the update could not move) the
  package counts as missing and the service's PATH stands, as before
  the folder existed.

The doctor's `ea-bot: packages` row and a status light notice read the
same listing and, for a package of `requirements.txt` the environment
lacks (or holds below its floor, the doctor only) and the release's
folder does not bring, name the fix that can work on the install. When
the assistant's account holds its environment, that is `sudo -u ea-bot
<venv>/bin/python3 -m pip install -r <its copy of requirements.txt>`.
When another account holds the environment, it is `python3
scripts/update.py run` only where that run has a try to make: a release
layout, updates on, and a fill of the installed release that the updater
tries again (before that try is due, the fix says after when). On a
plain tree, with updates off, or for a package the pinned list does not
cover, that run installs nothing, so no command is named: the fix names
the install step for that environment ([SETUP.md](SETUP.md), "Python
packages in three places", step 2) and says the choice is yours. The
assistant's home is the assistant's to rearrange, so the doctor and the
status light name no command that has you or root run a file by a path
there. That step runs as you, with no sudo: it builds the environment in
a folder of yours and copies it in as files, so it runs nothing from the
assistant's home. The doctor's row adds why the update left
it out, names what came from the list, and says when the copy is at
another commit than the installed release. `sudo -u ea-bot
<venv>/bin/python3 <its home>/ea-system/preprocessor/release_packages.py`
prints which folder the assistant's own Python takes, or the reason it
takes none.

When the assistant has no environment of its own, its tool calls run the
system `python3`, and the updater installs nothing there. The doctor's
row then asks that `python3`, as the assistant's account, which packages
of `requirements.txt` it holds, and warns with the names of those it
lacks or holds below their floor. The fix is the same install step
([SETUP.md](SETUP.md), "Python packages in three places"). The setup on
a Mac makes no such environment: there the row is about the `python3`
that the chat's tool calls run (the first on the chat service's PATH).
When another Python on the Mac holds the packages, the fix is `sudo bash
deploy/apply-host.sh`, which writes the service files again with that
Python first; the updater does not write them. Else the fix is one `pip`
command for that `python3`. When its version is
not 3.10 to 3.14, the packages do not install on it, and the fix is the
same step as above, which makes the environment. A Mac with no chat
has no row, since its scheduled runs take the `python3` the crontab
names; the `crontab: python3 for the jobs` row is about that one. There is also no row when `sudo` refuses the question or when no
usable answer comes within 30 seconds. An environment that is there but
does not work is a warning that says what is wrong with it.

### Where it does nothing

- `update.json` says `"channel": "off"`, or the tree is the hook's plain
  directory with no channel set: `status` reports this and `run` exits 0.
- In a container (`/.dockerenv`): the code is in the image. `check` still
  reports, and `apply` says to rebuild:
  `git fetch --tags && git checkout vX.Y.Z && docker compose build && docker compose up -d`
  (docs/docker.md, "Upgrade").
- No `release_key` in `update.json` and no `.release-key.pub` in the
  installed release to pin: nothing can be verified, so nothing is
  installed.

## The timer

**Linux.** `deploy/harden-permissions.sh` writes two system units when the
release layout exists, and enables the timer:

```ini
# /etc/systemd/system/tacitus-update.service
[Service]
Type=oneshot
User=<you>
Group=<your group>
SupplementaryGroups=ea
Environment=HOME=/home/<you>
ExecStart=<the services' interpreter> /opt/ea-system/scripts/update.py run
Nice=10
TimeoutStartSec=45min

# /etc/systemd/system/tacitus-update.timer
[Timer]
OnCalendar=hourly
RandomizedDelaySec=55min
Persistent=true
```

These are system units for the same reason the bot's unit is a system
unit. A user unit keeps the groups its user manager started with. It
cannot write the EA's group-`ea` state. `journalctl -u tacitus-update`
has each run.

**macOS.** `deploy/macos/install-services.sh` writes the LaunchDaemon
`<prefix>.tacitus-update`. It sets `StartInterval` to 3600 and runs
`run --jitter 900`. The updater waits up to 15 minutes first, because
launchd has no randomized delay. Output goes to
`~/.ea-private/logs/update.log`.

## What the user sees

- **The doctor**, `updates`: the installed version, the channel, the
  newest release on it, with `N changes behind` when it is newer than the
  installed one (counted in the cache's history at each check), the last
  apply and its result, the Python packages the update installed for the
  installed release from its pinned list, and any version held back. It
  warns when a version is held back (one that waits for a Python package
  names why the pinned list did not install it and the command that
  does), when the last apply failed or the last run
  stopped on an error (no trust root yet, no network), when a release
  changes the release key, when the timer has not checked in two days, or
  when a channel is set on a tree that still needs the root step. It
  never fails an install.
- **The morning briefing**: one line when the installed version changed
  since the last briefing, with the number of changes since then and the
  first two subjects, `Updated to v0.1.7 (3 changes: <first>; <second>…).`,
  and `Owner step: <step>.` when a release names one (`Updated to v0.1.7
  (from v0.1.5).` when no notes were recorded), and `It installed Python
  packages from the release's signed list: <name> <version>.` when the
  update installed any; or a version was held
  back, `Update v0.1.8 held back; running v0.1.7.` (for a missing package,
  `Update v0.1.8 waits for a Python package; running v0.1.7. Owner step:
  run <the command>.`)
  `run-agent.sh` appends it after the model's text, from the owner-private
  status (`preprocessor/update_status.py briefing-line`), and records it
  as said only once the post went out.
- **`version`** (or `/version`) in any chat room: the installed tag, its
  commit and the channel, with the newest release on the channel, the
  first three changes of the installed release, its owner steps and the
  link to its notes, and any held-back version. No model call.
  `python3 preprocessor/update_status.py notes` prints every change.

## The relay host

The public relay host runs no EA. Its updater is the same script with the
`relay` verb, run as root by `relay/tacitus-relay-update.timer` (hourly,
randomized) from the relay's own clone:

```
/usr/bin/python3 -I /opt/tacitus-relay/src/scripts/update.py relay
```

It follows `latest` unless `/etc/tacitus-relay/update-channel` names
another channel (one word: `latest`, `stable` or `off`), and keeps its
cache and status in `/var/lib/tacitus-relay/`. Its trust root is
`/var/lib/tacitus-relay/release-key.pub`, which is outside the clone that a
release replaces. The first run copies the clone's `.release-key.pub`
there. A new key is the operator's to copy in (the same rules as an
install's pin). For a newer signed release on `main` it exports that tag's
tree to a scratch directory and runs **that tree's**
`relay/install.sh --tag <vX.Y.Z>`. Then the script must exit 0, the clone
must be at the verified commit, and `http://127.0.0.1:8471/healthz` must
answer. Otherwise it runs the previous release's `install.sh --tag <old>`
and holds the version back.

The updater needs the following from `relay/install.sh`:

- `--tag vX.Y.Z` installs exactly that tag: the clone at
  `/opt/tacitus-relay/src` ends at the tag's commit, and the script exits
  non-zero when the relay does not answer `/healthz`.
- It writes `tacitus-relay-update.service` and
  `tacitus-relay-update.timer` into `/etc/systemd/system/`, with the text
  of the files of those names in `relay/`, and enables the timer.
  `--no-update-timer` leaves them out and removes installed ones.
- With `--tag` it takes the release key from
  `/etc/tacitus-relay/release-key.pub`, else from the updater's pin in
  `/var/lib/tacitus-relay/`, and keeps whether the relay serves the app
  (`--with-app`) as the unit it replaces had it. It takes the tag only
  when an ssh-ed25519 key of that file signed it, the tag object carries
  its own name (an older signed tag moved to a new name does not), and its
  commit is in `main`'s history.
- `--expect-commit <sha>`, which the updater passes before `--tag` when
  the release's `install.sh` takes it: the commit the updater verified,
  which the tag must name when the script fetches it.
- It installs the release's nginx snippets as
  `/etc/nginx/tacitus-relay/http.conf` and
  `/etc/nginx/tacitus-relay/server.conf`, the files nginx includes. Nginx
  never includes from the clone, which each update replaces. Every change
  goes in only when `nginx -t` passes with it, and nginx then reloads. A
  snippet that fails leaves the previous files in place, and the script
  exits non-zero after it updates the relay's unit. The updater takes that
  exit as a failed release: it runs the previous release's `install.sh`,
  whose snippets are the files left in place, and holds the version back,
  so the relay and its nginx config stay on one release. The operator
  fixes what `nginx -t` named and runs the release's
  `relay/install.sh --tag` again (docs/webchat-relay.md, "Running the
  relay", The nginx rule). `--no-nginx` leaves nginx alone, for this run
  and the updater's later ones, until `--nginx`.

An `install.sh` that takes no `--tag` (an older release) makes
`update.py relay` report this and install nothing.

## Supply chain

What an install trusts, and why a single compromised piece does not get
code onto it:

- **The release key, pinned on the install** ("The trust root"). The
  key that verifies a release is the one the owner's `update.json` pins,
  never a file in a release. A signed release that is malicious cannot
  move the trust root to a key of its own: a new key installs only after
  the owner adds it.
- **A release is on `main`.** The updater fetches `main` with the tags and
  installs a tag only when its commit is in `main`'s history. A leaked
  signing key cannot release a commit that never reached `main`, and
  `main` takes a commit only through a reviewed pull request.
- **One key type.** The pin and the committed key list hold only
  `ssh-ed25519` keys, and git must report an ED25519 signature.
- **The signing job.** The `release` job runs in the `release`
  environment, which only `main` deploys to, behind a required reviewer.
  Its one action is pinned by commit, with the version in a comment. One
  step has `RELEASE_SIGNING_KEY` in its environment: shell, `ssh-keygen`
  and git, a 0600 key file deleted before the step ends, nothing exported.
  The Python steps (the next version, the allowed signers, the verify, the
  notes) run without it.
- **Packages from the signed list only.** A Python package a release
  needs installs from its `requirements-pinned.txt`, read from the
  verified commit after the tag's checks: exact versions and sha256
  hashes, which pip and then the updater check on each file, no
  dependency resolution, wheels only, offline once downloaded, as the
  owner, into the new release's own folder ("New packages"). The index
  can make an install fail; it cannot change what installs.
- **The Mac app from the signed record.** Tacitus.app is not in the tree;
  the tree has its record (`deploy/macos/tacitus-native/helper.json`: the
  size, the sha256 and the code hashes of one build). A Mac installs only
  an app that is that build, so the release's signature covers the app
  too. CI accepts a new record only when GitHub's attestation says that
  `mac-helper.yml` built the app on a GitHub runner from a commit of
  `main`. The app's signature is ad hoc: it has no key that can leak.
- **Owner steps from signed history.** The briefing passes each owner
  step to the owner as an instruction, so the steps come only from commit
  messages in the verified range and the signed tag's message. A Release
  body or a pull request body can change after the merge; the updater
  shows a Release's list of changes and never takes a step from it.

What it rests on: the repository settings below. Whoever can change them,
or approve a release deployment, can make a release.

### The repository settings (the maintainer, once)

The workflow cannot create or see these settings. GitHub creates a
missing environment the first time a job names it. The new environment
has no protection rules. The job's first notice says only where the
key comes from.

1. **The `release` environment.** Settings > Environments > New
   environment, `release`:
   - Deployment branches and tags: *Selected branches and tags*, the
     branch `main` only.
   - Required reviewers: the maintainer, with *Prevent self-review* when a
     second maintainer can approve. Every release then waits in Actions
     for an approval. A run left unapproved is a release that does not
     happen.
   - Environment secrets: `RELEASE_SIGNING_KEY`, the whole private key.
     Then delete the repository secret of that name (Settings > Secrets
     and variables > Actions), so only the environment holds the key.
2. **A tag ruleset.** Settings > Rules > Rulesets > New tag ruleset,
   targets `refs/tags/v*` and `refs/tags/channels/*`, enforcement active:
   restrict creations, restrict updates, restrict deletions, block force
   pushes. Bypass list: the GitHub Actions app only (the token the release
   job pushes with). `channels/stable` is moved by hand
   (`scripts/cut-tag.sh --stable --push`). Give that one pattern its own
   ruleset with the repository admin role as its bypass, or move the
   pointer from a workflow.
3. **One review on `main`.** A branch ruleset on `main`: require a pull
   request before merging with one approving review, dismiss stale
   approvals on a new push, require the `ci` check, block force pushes and
   deletions, and no bypass. A sole maintainer needs a second account with
   write access to approve, since GitHub refuses an approval of one's own
   pull request.

An install's owner has nothing to do for the pin. A key change is the
one owner step, as "The trust root" says.

## One-time setup (the maintainer)

1. Generate a signing key on a machine you trust. Do not set a
   passphrase, because the workflow cannot enter one:

   ```bash
   ssh-keygen -t ed25519 -N '' -C tacitus-release -f tacitus-release
   ```

2. Create the `release` environment. Store the private key in it as the
   secret `RELEASE_SIGNING_KEY`. The secret value must be the full
   content of `tacitus-release` (see "Supply chain", the repository
   settings, step 1). Then delete the private key file, or keep it
   offline.
3. Copy the public key into the repository and merge it:
   `cp tacitus-release.pub .release-key.pub`. Commit the file
   `.release-key.pub` on a branch and merge that branch. The first green
   push to `main` after this merge produces the first signed release.
4. Set up the tag ruleset and the review on `main` (see "Supply chain",
   steps 2 and 3).
5. Mark the first stable release once it has been in use for a while. Run
   `scripts/cut-tag.sh --stable vX.Y.Z --push` on a checkout at that tag.

## Turning it on for an existing install

An install made before the updater existed has a plain `/opt/ea-system`
directory and no `update` key. It keeps deploying from its checkout's
hook until the owner turns updates on:

1. Pull the release that carries the updater (`git pull` in the checkout;
   the hook deploys it).
2. Set the channel: `{"channel": "auto"}` (or `latest`, `stable`) in
   `~/.ea-private/update.json`, mode 0600. Adding
   `"update": {"channel": "auto"}` to `~/.ea/config/ea-config.json` also
   turns updates on, as `auto`.
3. Run the root step once: `sudo bash deploy/harden-permissions.sh`
   (Linux) or `sudo bash deploy/macos/install-services.sh` (macOS). This
   moves the tree into the release layout and installs the timer.
4. `python3 /opt/ea-system/scripts/update.py status` shows the result. The
   next timer run installs the channel's newest release.
