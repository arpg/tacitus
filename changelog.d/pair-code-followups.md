- **A browser paired with a one-time code can be removed alone, and you hear of each pairing.**
  Settings has a new row, Paired browsers: each browser that signed in
  with a one-time code, when it was paired and last seen, and Remove.
  Remove signs that browser out at once and leaves the others. Until now
  the only way to undo a pairing was to replace the token, which signed
  every browser out. Browsers paired with the long-lived token keep
  working and show as one row. A browser paired with a code cannot make
  a code, remove another browser, add or approve a device or save a
  setting: those need the sign-in on your own network or the token.
- **Tacitus tells you when a browser pairs.** A pairing posts a notice in
  your DM and on the status icon, with the time, the kind of browser and
  the step to undo it. Several wrong codes in a few minutes post one
  notice too, at most once a day, and never stop a good code from
  working. Each code made and each pairing is a line in
  `webchat-pairing.log` beside the chat's store, never with the code.
- **A pairing link cannot be sent in the chat.** The composer refuses a
  text that holds one, the server refuses it before it stores it or hands
  it to a model, and the code in it stops working. The Pair a browser
  dialog clears the link when it closes.
- **Pairing codes have tighter limits.** One code works at a time (a new
  one ends the one before), at most six are made in ten minutes, a clock
  set back does not extend a code, and a restart ends it.
  `scripts/webchat-pair.py` makes no code when the chat's store or token
  is where another user could reach it, and says why.
