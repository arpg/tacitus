- **An old-style plugin you never adopted is now switched off, and it says how to switch it on.**
  A plugin from before the plugin lock (no `manifest_version`), which you
  never adopted, gets no chat trigger, no tool grant and no scheduled run.
  Earlier releases ran it with a warning. The refusal names the command
  that shows what it may do (`ea-plugin.py adopt <name>`; the same
  command with `--accept-capabilities` accepts it once you have read
  that): in the plugin's run log, once on the health channel, on the
  status light of the web chat, and in the doctor. A plugin counts as
  adopted by its folder, whatever name its `plugin.json` claims. A plugin you installed with
  `ea-plugin.py`, or adopted already, is not affected. Before you update,
  run the doctor: each row `plugin <name>: not adopted` is a plugin to
  adopt (docs/security-owner-steps.md, step 6).
- **A plugin that uses the ledger helper is refused there what you did not accept.**
  A ledger read or write through the helper that the plugin's accepted
  manifest does not grant is refused in the collector too, where it was
  allowed with a warning. The helper is a contract for a plugin's own
  code, not a wall around it. You are told once, with the lines to add to its `plugin.json`
  and the command that accepts them, and the doctor shows
  `plugin <name>: ledger access refused` until a run passes clean.
