- **The Graph gate's files point to the security design's new name.** Nine
  files that the gate's tree holds named `docs/SECURITY.md` in comments;
  they name `docs/security-model.md`. An install with the gate sees the
  audit's `graph gate: its list is the committed one` line turn to WARN
  until its owner runs `sudo bash deploy/enable-graph-gate.sh --update`.
  Nothing else changes.
