- **Which addresses are yours is now your own record.** Tacitus keeps
  your addresses and your institution's mail domains in a copy only you
  can change. Mail counts as yours, or as internal, only when that copy
  names the address or the domain too; a value written into the
  assistant's profile file changes nothing until you accept it. The copy
  is made from your profile at the next scheduled run, setup adds the
  answers you give it, and the doctor says when a value waits
  (`python3 preprocessor/owner_identity.py show`).
- **A pause only you can lift.** `python3 preprocessor/policy_switches.py
  pause` stops every model run until you run `resume`. The `ea_enabled`
  setting still pauses as before; the assistant's own account can write
  that file, so use `pause` when the stop must hold.
- **"Done" closes an item only where you said it.** When you say a short
  word like "done" or "yes", it closes an item only in the message you
  just sent. A short word from earlier
  in the conversation leaves the item open with a card to confirm.
- **A scheduled email closes the items its draft was written for.** An
  item named only in the scheduling request is not closed when the email
  goes out: you get a card to confirm it.
- **An item moved to another conversation is not merged without you.**
  When the assistant moves an item to another mail thread and then calls
  it a repeat of an item there, you are asked first. The same holds when
  it calls an older item a repeat of one it has just added: only the
  newer of two items is merged into the older without a card.
- **A work item the assistant says you finished waits on a card.** When
  Tacitus cannot find where you said a letter, review or form is done, a
  card now asks you; before, nothing was shown.
- **Who a sender copies does not open their mail.** A rule of yours for a
  domain, or for a person who is only copied on a message, keeps that
  mail closer and never lifts mail another rule keeps on your machine.
- **Turning a setting off shows as off everywhere.**
  `policy_switches.py set <switch> off` now writes the assistant's copy
  too, so its own notes say what applies.
