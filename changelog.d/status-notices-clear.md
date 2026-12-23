- **A status notice that asks for a step clears itself once the step is done.**
  The notice about the phone sign-in ("Phone sign-in changes soon") leaves
  the status light when the sign-in check passes, and shows in the
  history as cleared. It stays while Tailscale cannot be read, since the
  check has no answer then. A notice you must read, such as a rule that changed
  or web requests to check, still waits for Got it. The details of a
  safety check that failed now say how to check again at once after a fix.
- **Away from home, a status card no longer names a button it does not show.**
  Got it is drawn only when Tacitus is open on your own network. Through
  the connection for away from home, each notice now ends with "To clear
  this, open Tacitus on your own network." in place of "Tap Got it", and
  the card about your own AI model says to open Tacitus on your own
  network in place of "tap Open Models". A phone shows the new words once
  its copy of the app has updated itself.
- **A pairing link pasted into Slack is answered by the bot, not read by a model.**
  On a chat other than the web chat, a message that holds a pairing link
  gets a warning that says how to make a new code. No model turn starts,
  and where the web chat runs beside that chat the code stops working.
  Where the chat does not let the bot change your message, the warning
  asks you to delete it.
- **Mail cannot stop a turn the assistant starts itself.** A mail subject
  that reads as a pairing link or as a sign-in address no longer gets the
  warning in place of the hand-off or scheduling turn that quotes it. The
  turn runs, and the model reads the text with that part left out. Only a
  message you sent is answered as a pasted link or address.
- **The paused line in chat names the pause that holds.** When you paused
  the assistant yourself (`policy_switches.py pause`), the line says so
  and names `python3 preprocessor/policy_switches.py resume`, run in
  Tacitus's folder, not ea-config.json. For the pause in ea-config.json it names the setting
  and the same command, which lifts either pause.
