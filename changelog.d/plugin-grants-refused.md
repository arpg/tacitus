- **An old-style plugin you never adopted is now switched off, and it says how to switch it on.**
  A plugin from before the plugin lock (no `manifest_version`), which you
  never adopted, gets no chat trigger, no tool grant and no scheduled run.
  Earlier releases ran it with a warning. The refusal names the command
  that adopts it (`ea-plugin.py adopt <name> --accept-capabilities`): in
  the plugin's run log, once on the health channel, on the status light
  of the web chat, and in the doctor. A plugin you installed with
  `ea-plugin.py`, or adopted already, is not affected. Before you update,
  run the doctor: each row `plugin <name>: not adopted` is a plugin to
  adopt (docs/security-owner-steps.md, step 6).
- **A plugin's collector can use the ledger only as far as you accepted.**
  A ledger read or write that the plugin's accepted manifest does not
  grant is refused in the collector too, where it was allowed with a
  warning. You are told once, with the lines to add to its `plugin.json`
  and the command that accepts them, and the doctor shows
  `plugin <name>: ledger access refused` until a run passes clean.
