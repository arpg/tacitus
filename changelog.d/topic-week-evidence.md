- **An item that may belong with another open item says so, and one tap
  makes them one or keeps them apart.** When new mail starts a chain from
  the same sender within a week of an open item, or in the same project
  with a person both share, the new item's card on Home names the other
  one and offers Same matter and Not the same, each with its Undo. Same
  matter makes them one item; Not the same keeps them apart and Tacitus
  does not ask again. Nothing is merged or closed until you answer. Ask
  Tacitus to merge two items, or to undo a merge, in chat. Turn it off with
  `"merge_offer": "off"` in the private remote-llm.json.
- **Closing a reply you gave in another thread without a card waits for
  your record, and you can see how far it has to go.** `closure_policy.py
  show` and `progress` say how many more of your answers that kind of
  close needs before it happens without a card, and about how long that
  takes. When it starts, or stops, you get one line in your channel.
  `closure_policy.py hand <signal> quiet|ask|auto` sets any such kind of
  close by hand, in your own private file.
- **One list of everything closed without asking you.** Ask Tacitus what
  it closed without asking, or run `ledger.py unasked`: every close made
  without a card in the last 30 days, with whether it still stands. Not
  done on any of them opens it again.
- **Home lists no reply for an item merged into another open item.** The
  item it joined stands for both, as on the briefing.
