- **The mail mediator refuses a file path it cannot check, on every
  Python.** A file the assistant names for a mail step must lie inside
  its own folders, and the mediator must be able to look at every folder
  on the way. On Python 3.13 and later it used to pass a path through a
  folder it could not enter; it now refuses it with "cannot be checked",
  as Python 3.12 did. The folder attachment reads land in stays open to
  the mediator, so those reads work as before.
