- **The short scheduling rules can now be turned on.** The digest a
  scheduling turn can carry in place of the full rules
  (`"scheduling_digest": {"enabled": true}` in ea-config.json, still off
  by default) carries the current rules and is stamped, so a turn takes
  it instead of falling back to the full file. It names every section of
  the full rules, and lists the few a turn reads in the full file. The
  test wall fails when the rules change and the digest is not checked
  and stamped again. `scripts/sched_digest_eval.py table` shows which
  rules each recorded scheduling case touches; `ab --hosted` compares
  the two on up to ten cases.
