- **The doctor says when a mail or calendar setting names a source
  Tacitus cannot read yet.** Mail and calendars come only through
  Microsoft 365 today. `mail.backend` set to `gmail` or `macos`, or
  `calendar.backend` set to `google` or `macos`, is now a FAIL that says
  so, and the Microsoft sign-in is checked on every install. Nothing
  changes for an Outlook install: intake takes its mail and calendar
  client from one place (`preprocessor/accounts.py`), the first step
  toward Gmail and Mac accounts.
