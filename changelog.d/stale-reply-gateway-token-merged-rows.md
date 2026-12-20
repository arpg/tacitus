- **A reply to a message that moved gives a plain answer.** When a reply
  is asked for with the id of a message that was archived or moved and no
  conversation id, Tacitus says the id is stale and what to pass, and
  makes no draft; it no longer ends in an error trace.
- **The local model's access token and the mail client secret stay off the
  process list.** A chat turn on the on-prem model, an arm test run and a
  chat turn on an install without mail mediation no longer put the
  gateway token or the Graph client secret on a command line any local
  account can read; the assistant reads each from a file of its own.
