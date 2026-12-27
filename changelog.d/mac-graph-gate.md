- **On a Mac, the Graph gate can hold your Microsoft sign-in.** The Graph
  gate is an optional service with an account of its own: it keeps the
  Outlook sign-in, so no program of yours does, and it checks each
  request before it goes to Microsoft. `sudo bash
  deploy/enable-graph-gate.sh`, run from your git checkout, now works on
  a Mac with Apple silicon as it does on Linux, with the same options,
  and `--rollback` gives the sign-in back. Your sign-in moves only after
  the gate answers with it.
- **`--rollback` of the Graph gate says when it could not give the sign-in
  back.** On Linux and on a Mac, a file that cannot be copied stays with
  the gate, the command ends with an error, and `--update` starts the
  gate again.
- **The Graph gate answers many requests that come at the same moment.**
  Its waiting line held five callers, and the next one was refused.
