- **A Send on a second address of the app says where your passkey works
  and opens the same card there.** Your passkey answers only at the address
  it was made for, even when your password manager has it on every device.
  A Send card at another address (the relay's copy, the hosted copy) now
  says "Sending needs your passkey, which works at <host>." under its
  buttons, does not offer Send, and Open this there opens the same card at
  that address, where one tap sends. A tap that only then learns it says
  your draft is safe and nothing was sent, with the same button and a way
  to add a passkey for this address too. Settings' passkey row names where
  each passkey works.
- **The app has one address.** Opening the app by another of its own names
  (localhost or 127.0.0.1 on the computer itself, the tailnet name with a
  trailing dot, its short name) now goes straight to the address in your
  settings, so a laptop and a phone never end up on two names for one
  Tacitus.
