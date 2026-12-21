- **Where the Graph gate holds the Outlook sign-in, it signs in again from
  the chat too.** `connect Outlook` (or Sign in again on the status
  light) posts the same :lock: card; the tap's one-time token is made and
  checked by the gate itself, and the gate makes the link, trades the
  code and keeps the new sign-in in its own home, for the account it
  already held only. The bot passes the link out and your pasted address
  in, and never holds a token. A gate installed before this keeps its
  step at the computer, and the chat says so with the one root step that
  brings the chat's: `sudo bash deploy/enable-graph-gate.sh --update`,
  which now also finishes when the gate's sign-in is gone.
