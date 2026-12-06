# Changelog entries

A change that a person using Tacitus would notice adds one file here,
named after its branch or its pull request: `changelog.d/<branch>.md`.
Never edit `CHANGELOG.md` under `## Unreleased`; CI fails a pull request
that does, since two pull requests that add a line at the same place
conflict at the second merge.

A file holds one or more entries in the form `CHANGELOG.md` holds them:
a line that starts with `- `, a bold first sentence that says what
changes for the person, then the detail, the lines under it indented by
two spaces. Nothing else: no heading, no text outside an entry.

```markdown
- **A file can go by email with no message text.** When you ask for a
  file sent with no words, Tacitus makes the draft and attaches the
  file; the Send card says "No message text".
```

A name uses letters, digits, `.`, `-` and `_` and ends in `.md`; for a
branch `feature/x`, write `feature-x.md`.

Commands (`scripts/changelog_fragments.py`):

```
python3 scripts/changelog_fragments.py list            # the unreleased entries, newest first; changes nothing
python3 scripts/changelog_fragments.py check           # every file here parses; each one that does not is named
python3 scripts/changelog_fragments.py fold --version v0.3.0   # a named version: the entries into CHANGELOG.md, the files removed
```

Each release's GitHub Release lists the entries of the files it added,
under "What changed" (docs/updates.md, "Release notes"). A named version
(`#minor` or `#major`) is a pull request that runs `fold` and carries
the marker; the fold puts every entry under `## vX.Y.Z (date)` in
`CHANGELOG.md`, newest first, and removes the files.
