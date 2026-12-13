- **A deploy restarts the mail mediator when any preprocessor module changes.** The hook
  named five files, so a change to a module the mediator imports (the lock, the trust
  check, the plugin registry) left it on old code. Any `preprocessor/*.py` change now
  restarts it, as for the tool gateway; docs and skills still do not.
