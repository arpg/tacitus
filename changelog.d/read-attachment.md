- **The EA reads an attachment in one step, and does not give up on it
  unchecked.** A new `mail_actions.py read-attachment` fetches a
  spreadsheet, Word file, PDF or text file from Outlook or Gmail and
  returns its text, under the same privacy rules as a download. A reply
  that says something cannot be done ("I have no tool to download it")
  now goes back once to be tried, in every chat, not only project rooms.
