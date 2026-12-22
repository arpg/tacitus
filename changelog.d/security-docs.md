- **The security design has a new address, and the owner's steps a page
  of their own.** The design moved from `docs/SECURITY.md` to
  `docs/security-model.md`, so `SECURITY.md` at the top of the
  repository is the one reporting policy GitHub shows. The doctor, the
  status light and the setup texts point to the new place.
  `docs/security-owner-steps.md` lists each step only the owner can
  take (the root step, the assistant's network limit, the web chat's
  private socket, the Graph gate's code, a plugin's secrets, a plugin to
  adopt), with when it is needed, what it restarts, how to see that it
  worked and how to undo it.
- **The security policy says what a report should hold and which
  releases get fixes.** `SECURITY.md` names the private reporting form,
  what to include, what happens next and that the newest release and the
  `stable` channel's release get fixes.
