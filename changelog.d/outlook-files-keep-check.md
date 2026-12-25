- **The files of Outlook mail you keep from hosted models are checked
  against the message itself.** Before the assistant gets a file of a
  message, Tacitus reads who is on the message and on its thread and
  applies your keep rules to them. When it cannot check, it hands over no
  file and says so. The files of other mail, and the files you ask for in
  chat with full reads on, come as before.
- **A saved e-mail that came as an attachment stays in your mail
  program.** The assistant does not get an attached `.eml` or `.msg` file,
  or a ZIP or Office file that holds one, because it has people of its own
  that the message does not name. Open it in Outlook or Gmail, or ask for
  it in chat with full reads on.
- **A ZIP file comes through only when Tacitus looked at everything in
  it.** Ordinary ZIP files and Office files, old and new, come as before.
  One that is damaged, has a password or is very large, and any other kind
  of archive (`.rar`, `.7z`, `.gz`), stays in your mail program, and
  Tacitus says so. In an old Office file, and in an object stored in a new
  one, Tacitus looks for the marks of a saved e-mail and does not open the
  objects.
