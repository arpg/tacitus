- **Home lists only what still waits on you.** A conversation is on Home
  only while its last message is Tacitus's question or card to you and
  less than five days old; an older one moves to Still open and comes back
  with a new message. Conversations brought over from the old chat need
  nothing until you write in them again
  (`python3 preprocessor/imported_threads.py --apply` clears the states
  they kept; without `--apply` it only lists them). A word in a
  conversation that looks like an item id no longer makes it an item,
  a card you pressed counts as done with on Home's record, and a card for
  an item you already saw follows the same Still open rule as the item.
