- **The Graph gate's files point to the security design's new name.** Nine
  files that the gate's tree holds named `docs/SECURITY.md` in comments;
  they name `docs/security-model.md`. The audit line `graph gate: its list
  is the committed one` shows WARN on an install with the gate until its
  owner runs `sudo bash deploy/enable-graph-gate.sh --update`. That command
  installs the whole committed gate tree at HEAD, so it also brings in every
  gate-file change merged since the last update, and it restarts the gate.
  Before it, read `--status` and keep the installed commit id for the undo.
