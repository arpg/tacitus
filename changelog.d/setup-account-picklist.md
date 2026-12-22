- **Setup lists your accounts to pick from instead of asking where your
  mail is.** The mail step opens on the accounts this computer already
  knows (an earlier setup's choice, your work address, a Microsoft or
  Google sign-in, GNOME Online Accounts and Thunderbird on Linux, and on a
  Mac the accounts in Mail and Calendar), each marked Outlook or Gmail.
  You tick yours or add one as kind and address; with two or more, setup
  asks whose mail the assistant works on, and the other Google accounts'
  calendars count toward your free time. The terminal, the setup page and
  `/setup` read the same list (`scripts/install/setup_accounts.py`). On a
  Mac, setup reads Mail and Calendar only where macOS already allows it;
  "Look in this Mac's Mail and Calendar" lets macOS ask once. An account
  only the Mac's own Mail reads, such as iCloud, is listed but cannot be
  picked yet. Outlook alone and Gmail alone write what they wrote before,
  and an answers file with `mail-source` still works.
