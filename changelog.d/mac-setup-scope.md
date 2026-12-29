- **Setup on a Mac shows a second way to a work account.** An Exchange or
  Google account that is in the Mac's Mail is listed as Outlook or Gmail,
  and also as "Read it through this Mac's Mail". That way still says "Not
  yet": it is being tested. When it opens, a pick names by itself which
  accounts, mailboxes and calendars Tacitus may read, and picking Outlook
  later takes the mail and the calendar there.
- **One command names your Mac's calendars.** For mail read through this
  Mac's Mail, `python3 preprocessor/native_accounts.py fill-scope` asks for
  the permission and adds the calendars of the accounts you chose. What you
  wrote in that file stays. An account you renamed in Mail is found again.
- **Setup says when it takes your mail off this Mac.** Setup run again with
  Outlook or Gmail picked says that your mail and calendar no longer come
  from the Mac, in the terminal and on the setup page.
