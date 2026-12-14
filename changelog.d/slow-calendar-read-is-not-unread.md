- **A slow calendar read no longer makes a reply say your calendars
  could not be read.** When the calendars answer slowly, a reply about
  an item uses the last good read, up to three hours old, and says how
  old it is when it gives a date or a time from it. With no such read, it
  says the read was slow, or which calendar could not be read, and only
  when you asked about a date or a meeting; otherwise it says nothing
  about your calendars.
- **Tacitus reads your calendars before a reply needs them.** The chat
  reads them when it starts and every 15 minutes, and reads the 90 days
  back (for the last meeting) every six hours instead of on each reply,
  so the first reply after a restart or a quiet spell does not wait.
- **A calendar the chat cannot read shows on the status light.** When
  the chat's lookup of meetings cannot read one of your calendars twice
  in a row, the light shows "A calendar cannot be read", as it does for
  the briefing's own read. An Outlook calendar shows only where your
  calendar is Outlook, and the next good read clears it. Its log names
  the kind of calendar and the error's type, never an address, and says
  a slow read apart from a failed one.
