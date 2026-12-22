- **Setup offers a work address once, in the right kind, when its domain
  says which service holds the mail.** Setup asks your computer's own
  resolver for the domain's MX records (one query, the domain name only,
  two seconds at most). When they name Microsoft 365 or Google Workspace,
  the address is listed once, with where that came from and how to add
  the other kind. A mail filter in front of the domain, an error or no
  network leave both kinds offered, as before. `EA_SETUP_MX=off` skips
  the query.
- **On a Mac, setup says which app macOS will name before it asks to read
  Mail and Calendar, and where to remove the permission after.** The
  setup page and the terminal explain that macOS names the app setup runs
  in, usually Terminal, and that a yes stays with it. Once macOS was
  asked, the list and the last steps name the two places to switch it off:
  System Settings, Privacy & Security, Automation and Calendars.
