- **The Mac accounts probe is safe to run on a Mac with real mail, and its report is ready to paste.** `scripts/dev/mac_accounts_probe`
  lists each Mail and Calendar account with its kind and a masked
  address, the ten newest messages of one account (date, masked sender,
  the subject's length, which threading headers it has, read state) and
  today's events (start, end, attendees, organizer). It reads no message
  text unless asked, opens Mail only on your word, raises no prompt in
  an SSH session (it asks Mail nothing there unless macOS says the
  permission is allowed), and names the app that holds each permission.
  The report says that it holds times, and a saved report is readable by
  you alone. `--via-terminal` runs it from SSH through Terminal on the
  Mac's screen and removes its temporary folder; `--show-personal` shows
  the real content on your own screen only.
  docs/macos-native-accounts.md has the design for the native backend:
  the row key, the helper, the gaps, the switch to Microsoft Graph and
  the order of build.
