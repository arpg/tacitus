- **Where the Graph gate holds the Outlook sign-in, root can let the chat
  sign it in again.** Off by default: the gate is still signed in again at
  the computer, and the chat says so. With
  `sudo bash deploy/enable-graph-gate.sh --chat-sign-in on` (after
  `--update` on an older gate), `connect Outlook` posts the same :lock:
  card; the tap's one-time token is made and checked by the gate itself,
  and the gate makes the link, trades the code and keeps the new sign-in
  in its own home, for the account it already held only. The flag says
  what it trades before it asks: pasting a sign-in address into the chat
  becomes the routine way back, and a program running as your user that
  is set against you could post a look-alike link (docs/security-model.md,
  Layer 6). `--update` now finishes when the gate's sign-in is gone, and
  the gate's status answer no longer waits on Microsoft.
