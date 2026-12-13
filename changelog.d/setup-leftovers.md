- **Setup asks the academic questions only when you pick academic work.**
  On the general pack, setup no longer asks for a style for external
  academics, a style for students or a tier for uploading letters of
  recommendation; each keeps its default, so the config files have the
  same keys. The organization question says Organization there and
  University/Organization on the academic pack. The Settings line under
  the mail rows names admissions mail only while the admissions switch
  is on. An academic install answers and writes exactly what it did.
- **The terminal setup wizard ends with the steps that are left.**
  `user_init.py` now ends with the list the setup page ends with, for
  your mode, computer, chat platform, mail, Drive accounts and Outlook
  sign-in: the packages, the sign-ins, the one root step and the
  checklist. The old list, with cron times the install does not use,
  connectors and a briefing on another model, is gone. A new install's
  config template names the web chat; choosing Slack writes Slack over
  it, and an install with no chat block still means Slack.
