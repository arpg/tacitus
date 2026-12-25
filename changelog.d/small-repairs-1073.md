- **A settings file that only cannot be read keeps your settings.** When a
  permission hid `ea-config.json`, `policy_switches.py resume` put the good
  file aside and your mode, quiet hours and other settings fell back to the
  defaults. The file now stays where it is, and the doctor and `resume` name
  the `chmod` that opens it. When `resume` cannot write your own copy, it
  names what refused the write and no longer tells you to run `resume`.
- **The doctor says when the assistant's Python environment is broken.** A
  system upgrade can remove the Python it links to; the assistant then uses
  the system's Python, which can lack packages. That is now a warning with
  the step that repairs it.
- **"That one is not mine" in chat is taken as that.** The assistant can run
  the command for it: the item closes, its mail stays in the inbox, and the
  briefing keeps a note of the kind of item. Before, it closed as work you
  had finished.
- **The Graph gate step tells you how to go back to the earlier gate.** It
  said there was no way back; the owner steps now give the two commands.
  The step's update command now names your git checkout, since the copy in
  `/opt/ea-system` has no git data and the script stops there.
